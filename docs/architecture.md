# NSAD-Control アーキテクチャ

NSAD-Control は、凍結済み NSAD エンジン（Λ³-NSAD, `lambda3-detector` 0.1.1）を**観測エンジンとしてのみ**使う、
ローカル起動のデモ／シャドーモード用 Web インターフェースである。設備への制御指令は一切出さない
（`/api/health` の `control_outputs: "none"`）。

```
 ┌───────────── ブラウザ (React + TypeScript + Vite, ECharts / SVG) ─────────────┐
 │ ObservationStore: 受信した全行を保持（描画は 100 ms ごとに標本化、行は落とさない）│
 │   WebSocket /ws  ← カーソル方式で順序どおり受信・再接続で再開（重複は破棄）         │
 │   REST /api/*    → 再生・シーク・途絶模擬・保存・復元・再起動・エクスポート          │
 └──────────────────────────────────────┬──────────────────────────────────────┘
                                        │ 127.0.0.1 のみ
 ┌──────────────────── バックエンド (Python 3.13 / FastAPI / uvicorn) ─────────────┐
 │ app.py      HTTP / WebSocket。制御は REST、配信は WS（pull 型・カーソル）          │
 │ runner.py   再生ペーシング（速度は壁時計の配分のみ）、単一ワーカースレッド、ロック │
 │ session.py  タイムライン（1 入力行 = 1 レコード）、シーク、チェックポイント、エポック │
 │ incidents.py 通信途絶インシデント集計（ウォーターマーク相関・層別）                │
 │ observer.py 管制画面の NSAD 観測アダプター（エンジンへの書き込みなし）       │
 │ synthetic.py / scenarios.py  再現可能な合成プラントとデモシナリオ                  │
 │ provenance.py  wheel SHA-256 と RECORD 全ファイル再検証                            │
 └──────────────────────────────────────┬──────────────────────────────────────┘
                                        │ import lambda3_detector（公開 API のみ）
          NSAD wheel（P1 承認ソース cc892877… から再現ビルド, SHA-256 df8f26b1…）
```

## 分離の原則

* NSAD のソースはこのリポジトリに**含めない**。`scripts/build_nsad_wheel.py` が公開リポジトリの固定コミット
  `cc892877e63a3080b7bddf575c0b965f155cbbb3` を `git archive` で取り出し、ハッシュ固定のビルドツールと
  `SOURCE_DATE_EPOCH` で wheel を再現ビルドし、`deploy/nsad_pin.json` の SHA-256 と照合する（不一致なら停止）。
* NSAD を import するのは `observer.py` だけ。数学実装の複製・内部状態の書き換え・エンジン改変は行わない。
  読み取りの範囲は [nsad_field_mapping.md](nsad_field_mapping.md) の Tier A（文書化された公開 API）と
  Tier B（アンダースコアなしの公開属性の読み取り）に限る。プライベート属性は読まない。
* 閾値・パラメータは既定値のまま。唯一の配備設定はコア参照の `K=3`（理由は [design_decisions.md](design_decisions.md) D-1）。

## 観測の流れ（1 行）

1. `Session._advance_one()` が入力行 `row` を 1 行だけ取り出す（`seq == row`）。
2. 受信行なら `ObservationHost.step()` が `CausalRateTransformer`（積算計→率）を通し、
   **同一入力**をコア（`StreamingNSADEngine`）と Phase 2（`ContextConditionedNSADEngine`）の両方に
   `process_chunk(X[1×6], frame_ids, timestamps[, context_tags])` で渡す（チャンクサイズは常に 1）。
3. 結果をそのまま JSON 安全な値に変換する（NaN/∞ → `null`、意味は隣の `status` が持つ）。
4. 未受信行（通信途絶模擬）は `kind: "lost"` として記録し、無音 4 行目と以後 15 行ごとに
   受信側ウォッチドッグとして `notify_comm_loss()` を呼ぶ。復旧行でエンジン自身が途絶イベントを返す。
5. ストリームの有限終端でのみ `flush()` する（通常のチャンク境界では flush しない）。

再生速度は「壁時計 1 秒あたり何行を処理するか」だけを決める。入力時刻・frame ID・チャンク境界は不変なので、
観測結果は速度に依存しない（`tests/test_session.py::test_batching_does_not_change_observations`）。

## 状態の一元管理

* 入力順序・エンジン状態・タイムラインはバックエンドだけが持つ。フロントエンドは複製を表示するだけ。
* エンジン呼び出しは単一ワーカースレッドで直列化し、`asyncio.Lock` で制御操作と排他する。
* WebSocket はカーソル（`session`, `rev`, `cursor`, `control`）で再開する pull 型。再接続は処理を起動しないので
  重複処理は起き得ず、クライアントは既知の行番号以下を破棄する（画面下部「重複受信破棄」カウンタ）。

## 時刻・エポック

* 3 つの時計を区別する：**観測時刻**（入力タイムスタンプ／元 frame ID）、**内部有効観測指数**
  （エンジンの `cumulative_valid_frames` に一致する 0 起点の通し番号、エピソードの `start_frame` 等）、
  **返却時刻**（結果が返った行と壁時計 `returned_wall_utc`）。
* エンジンは `epoch_id` を持たないため、統合側が `(stream_id, epoch_id, 内部有効観測指数)` を管理する
  （仕様 §10.7）。チェックポイント復元は同一エポックの継続として扱い、復元後最初の観測で
  累積台帳が保存値から非減少であることを検査して制御ログに記録する（`ledger_continuity`）。

## シークと復元

* 任意位置へのシークは入力位置の書き換えではなく、**状態復元＋再演算**で行う：
  対象行以下で、途絶計画の接頭辞が一致する直近の自動チェックポイント（200 行ごと）を読み込み、
  そこから対象行まで再演算する。該当がなければエポック先頭から全再演算する。
  後方シークは `rev` を増やし、クライアントには `reset`（`keep_until` = 再演算の起点行）を送る。
  自動チェックポイントも基点にする前に下記の受理検査を通す。
* 手動・台本チェックポイントは `<storage>/checkpoints/<id>/` の自己完結ディレクトリ
  （`core.ckpt`, `phase2.ckpt`, `rates.pkl`, `adapter.json`, `timeline.jsonl`, `control.jsonl`, `manifest.json`）。
  **保存は一つのトランザクション**（`backend/nsad_control/checkpoints.py`）：隠しステージングに全メンバーを書いて fsync し、
  最後に改名する。中断した保存は名前を持たないので復元され得ない。
* **受理は全体で一度**：ID 検証 → マニフェスト構造・必須メンバー・検証メタデータ → NSAD 由来（測り直し）→ 各ファイルの
  サイズと SHA-256（照合前に pickle を開かない）→ `load_checkpoint(expected_feature_names, expected_config[,
  expected_supported_contexts])` → モデル同一性 → **各メンバーが自己申告する入力位置とタイムライン・入力ストリーム・
  途絶計画・制御ログの相互整合**。共通 ID やファイルハッシュだけでは受理しない（QA #2 C01）。
  再監査後は、ファイルハッシュの直後に**封印**（保存領域の鍵によるマニフェスト全体の HMAC）、読込前に **NSAD ペイロード
  ダイジェストの再計算**、位置の後に**履歴整合**（エンジン状態の処理件数・台帳・計算件数・診断／通知数とタイムライン）を加えた。
  再々監査後は最後に**同一ストリームの再演算照合**（行 0 から保存位置まで再演算し、状態全体と各行をビット単位で比較）を行う。
  シーク基点の自動チェックポイントは、このプロセスが保存時にメモリに保持した状態指紋と一致するものだけを使う。すべて新しい
  `Session` オブジェクト上で行い、通ってから稼働セッションと交換するので、拒否時に稼働状態は変わらない。アップロード口は無い。
* 復元報告：同一性指紋の一致（コア／Phase 2）、Phase 2 台帳のビット一致、wheel SHA-256 の一致、通過した検査の一覧。

## リビジョンと状態スナップショット

* リビジョンは `<storage>/state/revision.json` に永続化したカウンタから払い出す。セッションの開始・復元・後方シークの
  たびに新しい値になり、再起動後も重複しない（空の保存領域では 0 から。記録が読めなければ時刻由来の下限から再開し、巻き戻さない）。WebSocket は自分が払い出していないリビジョンを持つクライアントを
  全件再同期する（同じ保存点の反復復元でも旧フレームや派生履歴が残らない）。
* 制御操作は対象セッションをロック内で確定する（`session_id` または `rev` の不一致は 409）。`GET /api/session` は
  ロック内で公開した直近のスナップショットを返し、実行途中の位置を見せない。

## アクセス境界

* `LocalOnlyMiddleware`（`backend/nsad_control/access.py`）を最外層に置き、REST と WebSocket に同じ条件
  （ループバックの接続元、ループバックの `Host`、許可オリジン）を課す。CLI はループバック以外へのバインドを拒否する。

## 性能（このコンテナでの実測）

* 1 行あたり処理時間：コア中央値 ≈1.1–1.6 ms、Phase 2 ≈0.5–0.7 ms（p99 ≈3–8 ms）。
* `operational_summary()` は 1 回 ≈2.6 ms のため毎行は呼ばず 1 Hz で更新。毎行の Stage 2／監査評価数は
  公開カウンタ（`engine.cusum.cumulative_*`）の差分から得る。
* チェックポイント保存 ≈26 ms、サイズ コア ≈0.8 MB / Phase 2 ≈0.5 MB。

Control-P2の配備・実行時の入力検査・Core単独CLIは [記録再生の契約](control_p2_replay.md) を参照。
