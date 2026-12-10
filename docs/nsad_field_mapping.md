# 公開 API で取得できる項目／取得できない項目 対応表

対象：`lambda3-detector` 0.1.1（P1 承認ソース `cc892877…`）。参照した公式仕様：
`NSAD/doc/technical`（同コミット）。

アクセス区分

* **A** — 文書化された公開 API の戻り値（`process_chunk` の `StreamingEngineChunkResult`,
  `operational_summary()`, `get_identity_fingerprint()`, `execution_info`, `state_memory_bytes()`,
  `notify_comm_loss()`, `flush()`, `save_checkpoint()`/`load_checkpoint()`）。
* **B** — アンダースコアで始まらない公開属性の**読み取りのみ**（学習済み境界の表示用）。書き込みはしない。
* **C** — NSAD-Control が公開値から導いた表示用の値（エンジンの判定ではない。画面上もそう明記）。
* **×** — エンジンが提供しない。NSAD-Control は値を創作せず「未実行／未提供／観測不能」と表示する。

## 画面項目 ↔ 取得元

| パネル | 画面項目 | 取得元 | 区分 |
|---|---|---|---|
| A | センサー値（エンジン入力） | 入力そのもの／`CausalRateTransformer` の出力 | 入力 |
| A | 元 frame ID・採取時刻 | `chunk.frame_ids` / `chunk.timestamps`（入力の写し） | A |
| A | 欠損・取得状態 | 未受信行は統合側の受信記録、観測不能は `operational_status` | A＋統合側 |
| B | 六観測器の実出力 | `chunk.gate1_per_scorer[<クラス名>]` | A |
| B | 合成スコア・BINARY・判定境界 1.0 | `gate1_score`, `gate1_binary`（`binary = score ≥ 1.0`） | A |
| B | レジーム・未知状態・余裕度・state | `gate1_regimes`, `gate1_unknown_mask`, `gate1_severity_margin`, `gate1_state` | A |
| B | 観測器ごとの閾値 τ（コア） | `engine.gate1.det.thresholds_per_regime`, `combined_tau`, `ll_floor`, `K_eff` | B |
| B | 観測器ごとの閾値 τ（Phase 2） | `engine.bundle.thr_matrix`/`thr_valid`, `combined_tau`, `composite_regime_to_tag`, `supported_contexts[tag].ll_floor` | B |
| B | ノード塗り（値 ÷ τ） | 上記 A/B からの表示上の正規化 | C |
| C | Stage 1 / Stage 2 / realtime 比 | `stage1_ratio`, `realtime_stage2_ratio`, `realtime_ratio` | A |
| C | 判定（realtime / Stage 2 / 監査） | `realtime_flagged`, `realtime_stage2_flagged`, `realtime_audit_flagged`（Control の項目名は `flagged`, `stage2_flagged`, `audit_flagged`） | A |
| C | 現フレームの Stage 2 リアルタイム値 | `realtime_stage2_ratio`（フレーム毎に 0 から始まり、そのフレームで返った判定だけが上げる。正値＝判定あり（新規計算 0 件でも既計算の値で判定が返る）、0＝判定なしと厳密ゼロを区別不能） | A |
| C | **処理呼出し 1 回の割当器の作業量**（現フレームの評価有無ではない） | `engine.cusum.cumulative_valid_frames` × `cumulative_stage2_active_fraction` / `cumulative_extra_audit_fraction` の行ごとの差分（因果的な遡及評価を含む）。Control の項目名 `stage2_evaluations`, `audit_evaluations` | B→C |
| C | 支配的センサー・符号・安定化レジーム | `dominant_sensor`, `dominant_sign`, `stabilized_regimes` | A |
| C | 四診断軸 Location / Variance / Coupling / Temporal | エピソード単位の `DiagnosedEpisode.spatial_verdict`（`path_a_z`, `path_b_z`, `deviated_components_*`, `sensor_*_z`） | A |
| C | 軸ごとの最大 \|z\| | 上記 z 値の成分（接頭辞 `location_` 等）の最大絶対値 | C |
| D | 現在タグ・支持済みタグ | 入力タグ／`fit_context_reference` に与えた参照タグ集合 | 入力 |
| D | HOLD | `operational_status == CONTEXT_UNSEEN_OR_THIN_HOLD`, `hold_mask` | A |
| D | 遷移窓内 / 定常の区分 | 支持済みタグ切替からの行数（60 行）による集計区分 | C |
| E | 累積逸脱台帳 | `frozen_cumulative_ledger` | A |
| E | 復元後の連続性 | 保存時の台帳値と復元後最初の観測値の比較 | C |
| F | エピソード・診断・処置・通知候補 | `diagnosed_episodes`, `lifecycle_decisions`, `emitted_notifications` | A |
| F | 遡及記録 | `retrospective_updates`, `retrospective_v51_episodes/decisions` | A |
| F | 観測時刻 ↔ 内部有効観測指数 ↔ 返却時刻 | エピソードの `start_frame` 等（有効観測指数）を統合側 `ValidClock` で frame ID・時刻・行へ対応付け、返却は記録時の行と壁時計 | A＋統合側 |
| F | 通信途絶インシデント | `notify_comm_loss()` の戻り値と復旧行の `comm_loss_events`（ウォーターマーク相関） | A＋C |
| G | wheel SHA-256・RECORD 再検証 | `direct_url.json`（PEP 610）と wheel の RECORD | 配備 |
| G | ソースコミット | `deploy/nsad_pin.json` の宣言（wheel SHA-256 に結び付け） | 配備 |
| G | 実選択経路 Standard / Optimized | `engine.execution_info["path"]`, `["reason"]`, `["environment"]` | A |
| G | 同一性指紋 | `get_identity_fingerprint()`（コア 6 領域＋合成、Phase 2 8 領域＋合成） | A |
| G | 処理時間 | 統合側で `process_chunk` の所要時間を計測 | C |
| G | 動的状態メモリ | `state_memory_bytes()` | A |
| G | チェックポイント | `save_checkpoint()` の SHA-256、`load_checkpoint(expected_*)` | A |
| G | 復元受理の位置照合 | エンジン `operational_summary()` の `last_frame_id`, `last_timestamp`, `cumulative_valid_frames`, `n_comm_loss_events`, `last_context_tag`, `frozen_cumulative_ledger`；前処理 `CausalRateTransformer.get_state()` の `last_id`, `previous_time`, `last_finite_time`, `previous`, `pending_loss` を読取専用で使用（書込なし） | A |

## 公開 API で取得できない項目（と NSAD-Control の扱い）

| 項目 | 状況 | 画面での扱い |
|---|---|---|
| フレームごとの「Stage 2 評価済み」フラグ | `realtime_stage2_ratio` は評価が無くても 0.0（真のゼロと区別不能）。公開カウンタの差分は遡及を含む呼出し単位の作業量で、現フレームの評価有無を表さない（7 シナリオ中、作業 0 なのに正値の行が実在：[gate2_work_scan.json](qa/gate2_work_scan.json)） | エンジン値は常に表示。正値は「判定あり」、0 は「未評価か厳密ゼロかは公開出力で判別不可」と明記。作業量は別項目「処理呼出しの作業」として表示（QA #2 で是正） |
| フレームごとの四診断軸の値 | 診断はエピソード確定時のみ | 「未実行 — 診断はエピソード確定時のみ」。直近の確定診断を出所付きで表示 |
| エポック ID | エンジンは持たない（仕様 §10.7） | 統合側で `(stream_id, epoch_id, 内部有効観測指数)` を管理 |
| 有効観測指数 → frame ID / 時刻の対応 | エンジンは有効観測の通し番号のみを返す | 統合側 `ValidClock`（`cumulative_valid_frames` と毎行一致検査） |
| wheel に埋め込まれたソースコミット | wheel は git コミットを持たない | ピン宣言として表示し、wheel SHA-256 と RECORD で検証 |
| コア `operational_summary()` の台帳スカラー | 要約に台帳値は無い | 行ごとの `frozen_cumulative_ledger` を使用 |
| 毎行の運用要約 | `operational_summary()` は 1 回 ≈2.6 ms | 1 Hz で更新（毎行の値は chunk 結果から） |
| 指令切替直後のデバウンス | エンジンに無い（仕様 §10.10/10.11）。切替直後に `transition_plus_deviation` の通知候補が出る | 隠さず表示し、遷移窓（60 行）と定常で警報行数を分けて集計。D パネルの集計は表示中の行までのタイムラインから数える（INSPECT で後の行を含めない。再監査 Minor） |
| 観測不能・HOLD 行のスコア | NaN / −1 / False の既定値 | `null` に変換し、運用状態を併記 |
| 観測器ごとの閾値の正式な「割合」 | エンジンの判定は合成スコアのみ | 値 ÷ τ は表示上の正規化と明記 |

## チェックポイント受理で読む状態フィールド（独立再監査 C01）

受理時の履歴整合は、エンジンの `get_state_dict()` を**読むだけ**で、書込や数学の複製は無い。対応するタイムライン側の値は
すべて既に毎行記録しているもの。

| `get_state_dict()` のフィールド | 照合するタイムライン側の値 |
|---|---|
| `format_version`（コア `nsad_stateful_streaming_v3`、Phase 2 `nsad_phase2_context_streaming_v2`） | 固定ピンの値 |
| `op_counts`（非 0 の項目） | フレーム行の `status` の度数 ＋ 途絶イベント数（`COMM_LOSS_GAP`） |
| `cusum_state.frozen_cum_ledger` | 最後の非 null の行 `ledger`（無ければ 0.0）。ビット一致 |
| `cusum_state.cumulative_stage2_eval_frames` / `cumulative_extra_audit_frames` | 各行 `gate2.stage2_evaluations` / `audit_evaluations` の総和（全行で値がある場合） |
| `lifecycle_realtime_state` / `lifecycle_retro_v51_state` の `total_diagnosed_episodes`・`total_emitted_notifications` | 該当エンジン・チャネルの `episode` イベント数、`emits_notification` の `decision` イベント数 |

`x_hist` や CUSUM のリングバッファは前処理後の内部値で、タイムラインに対応する記録が無いため照合に使わない。

### 再演算照合で比べる状態（独立再々監査 C01）

集計値の照合に加え、復元時は `get_state_dict()` の**全体**（両エンジン）、前処理 `get_state()`、統合側の有効観測時計を、
同じ入力を行 0 から再演算した結果とビット単位で比べる（`checkpoints.state_fingerprint`）。読取と公開 API による再演算のみで、
NSAD の状態への書込は無い。状態内に入れ子の pickle として格納された部分（ライフサイクルのリングバッファ等）は、復号した
中身を比べる。
