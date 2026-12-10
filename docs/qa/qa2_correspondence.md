# 独立 QA #2（NO-GO）指摘への対応表

* 監査基準：`a102b11e05c1d615e3d07041467a7640fc89b54d`（main）
* 監査 HEAD：`d271efc0d139476f11804276313680c859fc0e6b`（[miosync-masa/NSAD-Control#2](https://github.com/miosync-masa/NSAD-Control/pull/2)、監査証拠。本修正では変更しない）
* 指摘：Critical 1（C01）・Major 8（M01〜M08）・Minor 5（m01〜m05）。f01（Alibaba・実運用）は範囲外のため未着手。
* NSAD 本体・数学・閾値・wheel ピンは変更していない（`deploy/nsad_pin.json` 不変、エンジン出力は修正前と同一。§4）。

再現と確認は Codex の独立ハーネス（PR #2 の `audit/mvp/`）を**修正前コード（a102b11）と修正後コードの両方**へ同じ手順で当てて行った。
結果ファイルは [`qa2/before/`](qa2/before) と [`qa2/after/`](qa2/after)。ハーネスへの変更は互換のための 4 行だけで、
差分を [`qa2/harness-compat/`](qa2/harness-compat) に置いた（§3）。

## 1. 対応表

| ID | 重大度 | 修正 | 主な変更 | 回帰試験 | 独立ハーネス：修正前 → 修正後 |
|---|---|---|---|---|---|
| **C01** | Critical | 前処理・両エンジン・有効観測時計・入力位置・タイムライン・途絶状態を**一つの保存トランザクション**（ステージング→全ファイル fsync→rename）で書き、受理前に**状態の位置と相互整合**を検証（前処理の `last_id`/`previous`/`pending_loss`、各エンジンの `last_frame_id`・有効フレーム数・途絶回数、Phase 2 のタグと凍結台帳、時計の対応、制御ログ）。SHA 一致だけでは受理しない | `checkpoints.py`（新規）、`session.py`（`restore`、`_auto_base`） | `test_checkpoint_acceptance.py`：`test_mixed_position_member_is_refused`（rates/core/phase2/adapter を別位置と差替え、マニフェストを再ハッシュしても拒否）、`test_mixed_timeline_is_refused`、`test_member_from_another_scenario_is_refused`、`test_consistent_checkpoint_restores_bit_identically`、`test_tampered_auto_checkpoint_is_not_used_for_seek` | `mixed_checkpoint`：復元 **200**・row 110 が `OBSERVED_NORMAL→UNOBSERVABLE_MISSING_VALUE`・同一性検証 true/true → 復元 **400**（拒否理由例「preprocessor stands at frame 99, timeline at frame 109」） |
| **M01** | Major | リビジョンを保存領域の永続単調カウンタ（`state/revision.json`）から払い出し、開始・復元・後方シークで必ず新値。払い出していない `rev` のクライアントは行・制御ログとも全件再同期。空の保存領域は MVP と同じく 0 から、記録が壊れても巻き戻さない | `session.py`（`RevisionCounter`）、`app.py`（WS `reset` に `control_keep_until`・`session`） | `test_repeated_restore_resynchronises_a_connected_client`、`test_legacy_reconnect_with_a_superseded_revision_is_fully_resent`、`test_revisions_are_never_reissued_across_processes` | `repeat_restore_cursor`：rev **2→2**、受信 `["status"]`、reset なし → rev **3→4**、`["reset","records","control","status"]` |
| **M02** | Major | マニフェスト v2：必須ファイル集合の完全一致（余剰・欠落とも拒否）、全メンバーの SHA-256/サイズ、エンジン状態の NSAD ペイロード SHA、wheel/commit の形式とピン・導入済み wheel との一致、`runtime_provenance=VERIFIED`、`state` 位置要約、未知フィールド拒否 | `checkpoints.py`（`validate_manifest`/`verify_members`/`require_runtime_identity`） | `test_incomplete_or_mismatched_metadata_is_refused`（timeline/control エントリ欠落・wheel 相違・commit 相違・ペイロード SHA 欠落・state 欠落・旧形式・改名）、`test_unexpected_or_missing_member_files_are_refused` | `checkpoint_validation`：timeline ハッシュ欠落 **200**、wheel 相違 **200** → いずれも **400** |
| **M03** | Major | 操作対象（`session_id`）をロック内で確定し、不一致は 409。`GET /api/session` は各ロック内変更の末尾で公開したスナップショットを返す（シーク途中の位置を見せない） | `runner.py`（`_target`、`_publish`）、`app.py`（`Targeted`）、`store.ts`（`command()`） | `test_command_target_is_fixed_inside_the_lock`、`test_status_never_shows_a_half_applied_seek`、`test_stale_session_commands_are_refused_over_http` | `concurrent_start_save`：保存が**旧セッション**（`pending_save_used_current_session` **false**）→ **true** |
| **M04** | Major | 各結果を返却行に結び付け、INSPECT では選択行までに返却された診断・通知・復旧だけを表示。未復旧インシデントは「継続中・最終更新行時点の値・row N 時点で未復旧」と表示 | `timeline.ts`（新規）、`App.tsx`、`Notices.tsx`、`EpisodeDetail.tsx`、`Gate2.tsx` | `frontend/tests/timeline.test.ts`：INSPECT は後の返却を見せない／復旧は確認行より前に出さない／一部のみ既知の項目 | `diagnosisBeforeReturn` **true→false**、`incidentUsesFutureRecovery` **true→false**（row 315 表示：「復旧確認」→「rows 303– 継続中 … row 315 時点で未復旧」） |
| **M05** | Major | 接続断中の値は消さず**履歴として明示**：全幅バナー（最終受信行・返却時刻・「現在の設備状態ではありません」）、各パネルの「履歴 · HISTORY — 接続断」刻印と減光、取得状態「接続断 · 以下は履歴」 | `App.tsx`、`Telemetry.tsx`、`timeline.ts`（`staleNotice`）、`styles.css` | `timeline.test.ts`：disconnected screens label their values as history | 値は従来どおり残る（`shown: true`）が、修正後は履歴と明示（[`after/disconnected-1920.jpg`](qa2/after/disconnected-1920.jpg)）。消すと直前の経緯が読めないため保持を選択（D-17） |
| **M06** | Major | LIVE の情報地平に有限終端行を含め、終端 flush の通知候補を LIVE 履歴に表示 | `timeline.ts`（`knownRow`）、`Notices.tsx` | `timeline.test.ts`：LIVE horizon includes the finite end row | `unknown_tag_hold.flush_return_row_visible_at_live` **false→true** |
| **M07** | Major | ローカル専用境界：CLI はループバック以外のバインドを拒否（exit 2）。REST と WebSocket に同じミドルウェアで接続元・`Host`・`Origin` を検査（不一致は 403／WS 1008） | `access.py`（新規）、`__main__.py`、`app.py` | `test_rest_and_ws_share_one_local_boundary`、`test_remote_peer_is_refused_even_with_local_headers`、`test_cli_refuses_a_non_loopback_bind` | `access_boundary`：未登録 Origin の WS **hello**、preflight **400** → WS **HTTP 403 で拒否**、preflight **403**。同一オリジンのローカル読取は 200 のまま（認証は未実装、共有ネットワークへの公開は禁止） |
| **M08** | Major | 起動・復元の前に由来（RECORD・PEP 610 受領書）を再計測し `VERIFIED` 以外なら 409。拒否時は稼働セッション・再生状態を変更しない | `provenance.py`（`require_verified_provenance`）、`runner.py`、`app.py` | `test_unverified_nsad_refuses_start_and_restore_without_touching_the_session`、`test_refused_restore_keeps_the_running_session` | `provenance_runtime`（使い捨て venv で受領書のハッシュを改変）：`session_start_http` **200 → 409** |
| 中断保存 | （C01/M02 受入条件） | ステージング名は ID として不正、起動時に残骸を削除、一覧・自動復元基点から除外 | `checkpoints.py`、`runner.py`、`session.py` | `test_interrupted_save_leaves_nothing_restorable`、`test_staging_names_cannot_be_checkpoint_ids` | — |
| Gate 2 | （受入条件） | 「処理呼出しの作業数（遡及を含む）」と「現フレームの Stage 2 値・判定・監査フラグ」を分離表示。正値＝判定あり（新規計算 0 件でも既計算の値で判定が返る）、0 は「判定なし／判定して厳密 0」を公開出力では判別不可と明示 | `Gate2.tsx`、`timeline.ts`（`stage2Reading`/`stage2Work`）、`scripts/gate2_work_scan.py` | `test_gate2_call_work_and_current_frame_reading_are_distinct`、`test_gate2_judgment_without_new_computation_full_tour_row_432`、`timeline.test.ts`（Gate 2） | §2 |
| **m01** | Minor | 四軸ピーク列の見出しを「\|z\|最大成分 · 符号付き」とし、セルのツールチップに成分名と z を表示 | `Gate2.tsx` | ブラウザハーネス `checkAxes`（値・成分名） | 符号付き値（-0.56, -2.64）は見出しどおりの表示に |
| **m02** | Minor | インシデントに `dropped_frames_basis`（`engine_estimate`／`frame_id_gap`／`elapsed_time_estimate`）を付け、集約後も推定であることを保持・表示 | `incidents.py`、`format.ts`（`droppedText`） | `test_dropped_frame_counts_keep_their_basis` | 「欠落 45」（推定の明示なし）→ エンジン層「欠落 N (推定 · NSAD dropped_frames_estimate)」、前処理層「欠落 N (frame ID 差分)」 |
| **m03** | Minor | 長い ID（コミット・wheel・指紋・boot ID・ストリーム・チェックポイント）に全値の参照（ツールチップ）とコピー操作 | `Panel.tsx`（`KV full`、`CopyButton`）、`Integrity.tsx`、`Telemetry.tsx` | ブラウザハーネス（復元操作を含む全工程） | — |
| **m04** | Minor | 対応表の Stage 2／監査の出典を生フィールド `realtime_stage2_flagged`／`realtime_audit_flagged` に訂正 | `docs/nsad_field_mapping.md` | — | — |
| **m05** | Minor | Control 自身のビルドを `setuptools==84.2.1`（ハッシュ固定、`deploy/control-build-requirements.txt`）＋`--no-build-isolation` に固定。CI の Python を 3.13.18、Node を 22.24.0 に固定し、CI に `npm test` を追加 | `backend/pyproject.toml`、`scripts/setup.sh`、`.github/workflows/ci.yml` | CI | — |
| f01 | Future | 範囲外（Alibaba・実運用・新規機能・意匠刷新には着手しない） | — | — | — |

既存 23 試験は維持した。変更は `test_api.py` の `client` フィクスチャのみで、M07 のためループバックの接続元・`Host`
（`http://127.0.0.1:8765`）を与える（5 行）。試験本体・期待値は無変更（リビジョンが空の保存領域で 0 から始まるため、
`rev=0` 再接続と `rev == 1` の期待もそのまま通る）。全体は **59 passed**（既存 23 ＋ 新規 36）、ruff・`tsc`・
`npm test`（6）・`npm run build` も成功。

## 2. Gate 2：作業数と現フレーム値の不一致・厳密ゼロ

`realtime_stage2_ratio` はフレーム毎に 0 へ戻り、そのフレームで確定した Stage 2 評価だけが値を上げる。作業数
（`cumulative_*_fraction × cumulative_valid_frames` の差分）は 1 回の処理呼出しで割当器が評価したフレーム数で、
**遡及を含む**。従来 UI は作業数 0 のとき値を「未実行」と隠していた。7 シナリオ全行の走査
（[`gate2_work_scan.json`](gate2_work_scan.json)、Standard）：

| 区分 | 件数 | 備考 |
|---|---|---|
| 作業 0・値 > 0（今回追加で観測） | core 3、phase2 3 | `checkpoint_restart` row 640（両エンジン）、`full_tour` core 672・1561、phase2 432・1571。いずれも遡及スパン返却行。旧 UI は「未実行」と誤表示 |
| 　うち報告された再現例 | full_tour row 432 phase2 | 作業 0/0 で Stage 2 比 1.106・Stage 2 判定 true・監査フラグ true（既計算の値による判定）。a102b11 の画面は 3 つとも「未実行」。修正後は「1.106」「判定あり · true」「判定 true」と作業「0 / 0 フレーム」を別表示（実ブラウザで確認）。回帰試験を追加 |
| 作業 > 0・値 = 0 | 0 | 本デモでは未観測。UI は値 0 を「未評価か厳密ゼロかは判別不可」と表示し、作業数を判定に使わない |
| 値が厳密 0（観測可能行） | 例：normal 899/899 | 公開出力では「未評価」と「評価して 0」を区別できない旨を表示 |
| 監査の作業 > 0 | 0 | 監査値はエンジンの `realtime_audit_flagged` をそのまま表示 |

## 3. 独立ハーネスの実行と互換差分

環境：Intel Xeon @ 2.10GHz、Python 3.13.18、Node 22（Chromium 1243 ＋ Puppeteer 25.19.0 を監査用ディレクトリに導入）。
修正前は `PYTHONPATH` を a102b11 のチェックアウトに向けて同じ手順で実行した。

| ハーネス | 修正前 | 修正後 |
|---|---|---|
| `operations.py`（Standard） | C01・M01・M02・M03・M07 を再現 | 全項目解消（[after](qa2/after/after-operations-standard.json)） |
| `provenance_runtime.py`（使い捨て venv） | 開始 200（M08 再現） | 開始 409。受領書は終了時に復元され、ハッシュ一致を確認 |
| `browser.cjs`（実 Chromium、Standard、7 シナリオ） | M04×2・M05・M06・m01・m02 を再現（exit 0） | M04 解消・M06 解消・ページエラー 0（exit 0） |
| `oracle.py`（Standard、7 シナリオ） | 不一致 0 | **不一致 0**（全チェック数も修正前と同数） |

互換差分（[`harness-compat/`](qa2/harness-compat)、PR #2 のファイルにそのまま適用可能）：

* `operations.py`：同時実行試験の ASGI クライアントの `base_url` を `http://audit.local` → `http://127.0.0.1:8765`（M07 の `Host` 検査で 403 になるため）。未登録 Origin の WS は修正後ハンドシェイクで拒否されるので、例外を記録値に変える（実行中断を防ぐ）。
* `browser.cjs`：Gate 2 の期待値を「作業数 0 なら『未実行』」から「観測可能なら現フレーム値」へ（本 QA が求めた意味の変更）。m01 のツールチップが「成分名: z = 値」になったため、成分名の比較で `:` 前を取る。

いずれも判定の向きを緩めるものではない。修正後の結果判断は Codex の再監査に委ねる。

## 4. エンジン出力の同一性

同じホストで修正前サーバーへ同じオラクルを当てた要約ハッシュと比べ、5 シナリオは完全一致。`comm_loss` と
`full_tour` の差はインシデント事象の `dropped_frames_basis` 追加と `dropped_frames_is_estimate` の訂正（m02）
**だけ**であることを、記録の全フィールド比較で確認した（エンジン値・状態・台帳・時計は不変）。監査報告の要約
ハッシュとの差はホスト（監査は AMD EPYC）によるもので、修正前コードでも同じ差が出る。

## 5. 未実施・制約

* **実 Optimized**：本ホストは適格 CPU（AMD EPYC 9V74）ではないため、Optimized を要求すると Standard へ
  フォールバックし、オラクルはこれを失敗として扱う。実 Optimized での 7 シナリオ一致は**適格ホストでの Codex
  再監査で確認が必要**（本 PR では主張しない）。
* `isolated_bind.sh`（Docker、0.0.0.0 バインド）は本環境で未実行。修正後の CLI は 0.0.0.0 を exit 2 で拒否するため、
  同スクリプトは「起動拒否」を確認する形に変わる（`test_cli_refuses_a_non_loopback_bind` で同等を確認）。
* `wheel_audit.sh` は wheel・ピン無変更のため再実行していない。
* 従来の失敗記録・監査証拠（PR #2、`docs/screenshots/` ほか既存結果）は変更していない。

## 6. 独立再監査（NO-GO）への対応

再監査（[miosync-masa/NSAD-Control#4](https://github.com/miosync-masa/NSAD-Control/pull/4)、HEAD `923b475` に対し 14 件中 11 件解消）で
残った C01・M02・M03 と、追加の Minor（D パネル集計）を直した。§1〜§5 の記録・証拠は残したまま、本節に追記する。
NSAD 本体・数学・閾値・wheel ピンは変更していない。再監査のハーネス（PR #4 の `audit/reaudit/`）は無変更で使った。

| ID | 再監査の指摘 | 修正 | 回帰試験 | 再監査ハーネス：`923b475` → 修正後 |
|---|---|---|---|---|
| **C01** | 同じ行で保存した別シナリオの CORE 状態（とその検証項目）を混ぜると受理され、直後の Stage 1 比 `0.04146→0.00932`、累積台帳 `5.76746→6.20268` | ① **封印**：マニフェスト全体（各メンバーの `sha256`・`bytes`・`nsad_payload_sha256` を含む）への HMAC-SHA256。鍵は保存領域 `state/checkpoint-seal.key`（0600、チェックポイント外）。pickle を開く前に検査 ② **履歴整合**：エンジン状態 `get_state_dict()` の状態別処理件数・累積台帳・累積 Stage 2／監査計算件数・診断数・通知数をタイムラインと照合（鍵を持つ者が封印を作り直しても拒否）。形式 v3 | `test_unsealed_combination_is_refused_by_the_seal`、`test_missing_or_forged_seal_is_refused`、`test_engine_state_from_another_scenario_at_the_same_row_is_refused`（core／phase2、封印を作り直した上で拒否）、既存の混在試験も封印を作り直して内容層で拒否されることを確認 | `other_stream_core` **200**（Stage 1 比・台帳が変化）→ **400**、稼働状態不変。他 7 種の混在も 400 |
| **M02** | 実体と異なる `nsad_payload_sha256` を宣言しても受理／検証項目の型不正で HTTP 500 | エンジンファイルの外装から `sha256(payload_bytes)` を再計算し、外装・マニフェストと 3 者一致を要求。`files` 項目がオブジェクトでなければ拒否。受理検査中の不正形式（型・欠落・pickle 破損）はすべて 400 | `test_declared_payload_digest_must_match_the_engine_file`、`test_malformed_member_entry_is_a_rejection_not_a_crash`、`test_malformed_checkpoint_is_refused_over_http_with_400` | `wrong_engine_payload_digest` **200**（稼働状態変化）→ **400**、`malformed_member_entry` **500** → **400** |
| **M03** | 同一セッションの旧リビジョンを指定した速度変更が受理され、設定が変化 | 本文の `rev` をロック内で現在値と照合し、不一致は 409 で何も変えない（`rev` 省略は従来どおり）。画面は受信済みの `rev` を常に送る（`store.ts` `commandTarget()`） | `test_stale_revision_commands_are_refused_and_change_nothing`（再生・一時停止・シーク・速度・途絶・保存の 6 操作、現在の `rev` は受理） | `revision_target` **200**・速度 8→32 → **409**・速度 8 のまま |
| Minor | load_switch row 3 の INSPECT で D パネルの警報行 遷移/定常がセッション全体の `73 / 21` | 表示中の行までのタイムラインから数える（`timeline.ts` `phase2AlarmRowsAt`）。見出しに「row N まで」、ツールチップに母数を表示 | `timeline.test.ts`：D panel alarm rows are counted up to the inspected row | ブラウザ `early_inspect_transition_tally` **`73 / 21`** → **`0 / 0`**（row 3 までの実警報行 0） |

### 6.1 再監査ハーネスの実行（Standard、本ホスト）

| ハーネス | 結果 | 証拠 |
|---|---|---|
| `operations.py`（修正前 `923b475`） | 3 件を再現：`other_stream_core` 200、`wrong_engine_payload_digest` 200、`malformed_member_entry` 500、`revision_target` 200 | [`before-923b475-operations-standard.json`](qa2/reaudit/before-923b475-operations-standard.json)（500 のトレースバックは [`.log`](qa2/reaudit/before-923b475-operations-standard.log)） |
| `operations.py`（修正後） | 混在 8 種・マニフェスト 6 種すべて 400 かつ稼働状態不変、`revision_target` 409。アクセス境界・正規位置の復元・リビジョン・同時実行・中断は修正前と同一 | [`after-operations-standard.json`](qa2/reaudit/after-operations-standard.json) |
| `matrix.py`（基準 `a102b11` ↔ 修正後、独立オラクル） | exit 0。両経路とも 7 シナリオ **7,707 レコード・92,445 比較**が一致、基準との差は m02 の派生メタデータのみ（comm_loss 22、full_tour 14 項目）、Gate 2「作業 0・Stage 2 正値」6 件 | [`after-matrix-standard.json`](qa2/reaudit/after-matrix-standard.json) |
| `browser.cjs`（実 Chromium、修正後） | exit 0、ページエラー 0。D パネル row 3 は `0 / 0`、row 432 の Stage 2 表示は従来どおり | [`after-browser-standard.json`](qa2/reaudit/after-browser-standard.json)、[`after-stage2-row432.jpg`](qa2/reaudit/after-stage2-row432.jpg) |
| `scripts/qa2_resealed_mix.py`（追加） | 再監査と同じ混在を、**封印を鍵で作り直した上で** HTTP から復元：8 種すべて 400・稼働状態不変、正規の復元は 200。`other_stream_core` の拒否理由は「core engine's cumulative ledger 6.202678916592352 differs from the timeline 5.767459707298702」（再監査の観測値そのもの） | [`after-resealed-mixes.json`](qa2/reaudit/after-resealed-mixes.json) |

再監査ハーネスの混在は、メンバーと一緒にマニフェストの検証項目も持ち込むため、修正後は**封印**で拒否される。内容層
（位置・履歴）が単独でも拒否することは、封印を作り直す上記スクリプトと回帰試験で示した。マトリクスの基準は再監査と
同じ `a102b11`。最初に `923b475` を基準にした試行は、両者とも m02 を含むためハーネスの「m02 のみ」比較の前提外となり、
comm_loss row 303 で停止した（exit 1、[`failed-baseline-923b475-matrix.log`](qa2/reaudit/failed-baseline-923b475-matrix.log)。製品の不一致ではなく比較元の選択誤り）。

全体は **74 passed**（既存 59 ＋ 新規 15。既存試験の期待値は維持、封印導入に伴い混在試験は封印を作り直す補助を通す）、
ruff・`tsc`・`npm test`（7）・`npm run build` も成功。実 Optimized は本ホストで実行できない（§5 と同じ）。

### 6.2 既知の制約（新たに生じるもの）

* 封印の鍵は保存領域ごと。チェックポイントを別の保存領域へコピーしても受理しない（再保存が必要）。鍵を消すと既存の
  保存はすべて受理されない（拒否されるだけで、稼働状態は変わらない）。
* v2 以前の保存は受理しない（`nsad_control_checkpoint_v3`）。
* 鍵を読める者は封印を作り直せる。その場合も履歴整合で拒否するが、エンジン状態のうちタイムラインに対応記録が無い
  内部値（`x_hist`、CUSUM のリング）は照合していない。

## 7. 独立再々監査（NO-GO）への対応

再々監査（[miosync-masa/NSAD-Control#5](https://github.com/miosync-masa/NSAD-Control/pull/5)、HEAD `21d2551`）で M02・M03・D パネルの解消と、
row 110 の混在の拒否が確認された。残った C01（row 3）と追加の Major（初回の鍵作成の中断）を直した。§1〜§6 の記録・証拠は残したまま追記する。
NSAD 本体・数学・閾値・wheel ピンは変更していない。

| ID | 再々監査の指摘 | 修正 | 回帰試験 | 再々監査ハーネス `closure.py`：`21d2551` → 修正後 |
|---|---|---|---|---|
| **C01** | row 3 では両系列の位置・件数・台帳・ライフサイクル集計が一致し、鍵で再封印した別系列の CORE 状態が受理された（Stage 1 比 `0.09476→0.12161`、続く 32 行すべて相違） | 受理の最後に**同一ストリームの再演算照合**：固定ストリームと途絶計画を行 0 から保存位置まで再演算し、状態全体（両エンジン `get_state_dict()`・前処理・有効観測時計）をビット単位で、タイムラインを各行で照合（D-21）。シーク基点の自動保存は、保存時にメモリに保持した状態指紋との一致を要求 | `test_resealed_state_of_another_stream_with_equal_totals_is_refused`（row 3、core/phase2/rates/timeline を再封印して拒否。adapter は両系列で同一バイトのため差替えても不変で受理）、`test_genuine_checkpoints_equal_a_replay_of_their_stream`、`test_auto_checkpoint_state_must_equal_what_this_process_saved` | `initial_prefix_row3.with_reseal` **200**（32 行相違）→ **400**「checkpoint state is not this stream's state at row 3: core differ from a replay of the stream」、稼働状態不変、正規に戻すと 200 |
| **追加 Major** | 初回の鍵作成中に SIGKILL すると 0 バイトの鍵が残り、再起動後の保存が 400。自動保存の失敗でシークが 400 になり、状態 API の head 0／レコード 200 | 鍵は一時名で書き込み・fsync 後に最終名へハードリンクで公開（部分的な鍵は最終名に現れない）。起動時に一時ファイル削除と鍵の用意、壊れた鍵は退避して作り直し（旧鍵の保存は拒否のまま、復元側は鍵を作らない）。行の処理に付随する保存の失敗は制御ログに記録して続行、操作失敗時も公開状態を更新（D-22） | `test_interrupted_first_key_creation_never_publishes_a_partial_key`（実 SIGKILL）、`test_damaged_key_is_replaced_for_saving_and_lost_key_keeps_old_saves_refused`、`test_a_failed_save_while_advancing_keeps_state_and_timeline_together` | 鍵 **0 バイト**・保存 **400**・シーク **400**・head **0／200** → 最終名に鍵なし（一時ファイルのみ）・保存 **200**・シーク **200**・head **201／201** |

### 7.1 実行（Standard、本ホスト）

| ハーネス | 結果 | 証拠 |
|---|---|---|
| `closure.py`（無変更、`21d2551`） | 両指摘を再現（row 3 再封印 200・32 行相違、鍵 0 バイト・保存 400・head 0／200）。M02・M03・row 110 は合格 | [`before-21d2551-closure-standard.json`](qa2/recheck/before-21d2551-closure-standard.json) |
| `closure.py`（無変更、修正後） | **鍵中断の段で停止（exit 1、"first-key hook not reached"）**。ハーネスは「最終名に 0 バイトの鍵がある瞬間」で一時停止させるが、修正後はその瞬間が存在しないため子プロセスが保存を完了した | [`after-closure-standard-unmodified.log`](qa2/recheck/after-closure-standard-unmodified.log) |
| `closure.py`（互換 4 行、修正前後） | 停止点を「32 バイトの鍵がまだ無い状態で鍵のバイトを生成する瞬間」に一般化し、鍵が無い場合の記録を `null` にした（[差分](qa2/recheck/closure-compat.diff)。修正前では元と同じ瞬間で止まり、結果も無変更版と同じ）。修正後：row 3 **400**・row 110 **400**・M02 3 件 **400**・M03 6 操作 **409**・鍵中断後の保存 **200**・シーク **200**・head **201／201** | [`before-…-compat.json`](qa2/recheck/before-21d2551-closure-standard-compat.json)、[`after-closure-standard-compat.json`](qa2/recheck/after-closure-standard-compat.json) |
| `operations.py`（PR #4、無変更） | 混在 8 種・マニフェスト 6 種すべて 400・稼働状態不変、旧リビジョン 409。アクセス境界・正規位置の復元・リビジョン・同時実行・中断は前回と同一 | [`after-operations-standard.json`](qa2/recheck/after-operations-standard.json) |
| `matrix.py`（基準 `a102b11`） | exit 0。7 シナリオ **7,707 レコード・92,445 比較**一致、差分は m02 のみ、Gate 2 6 件。候補側の検査結果は前回（`21d2551`）と同一 | [`after-matrix-standard.json`](qa2/recheck/after-matrix-standard.json) |
| `browser.cjs`（実 Chromium） | exit 0、ページエラー 0、D パネル row 3 `0 / 0` | [`after-browser-standard.json`](qa2/recheck/after-browser-standard.json) |
| `scripts/qa2_replay_scan.py`（追加） | 誤拒否の確認：7 シナリオを 61 行ごと（＋row 3・110・終端）、運用者の途絶操作、復元後の継続、計 **152 点で不一致・誤拒否 0**（生きた状態＝再演算＝保存→受理→復元） | [`after-replay-scan.json`](qa2/recheck/after-replay-scan.json) |
| `scripts/qa2_resealed_mix.py` | 前回の 8 種の再封印混在も引き続き 400、正規 200 | [`after-resealed-mixes.json`](qa2/recheck/after-resealed-mixes.json) |

開発中、比較の正規化が NSAD の入れ子 pickle（ライフサイクルのリングバッファ）のバイト列に頼っていた段階では、
**正規の保存 8 点を誤拒否した**（同じ中身でも pickle のメモ順が異なる、内部の set を比較できずバイト比較に落ちた）。
復号した中身・整列した set で比べるよう直し、上の 152 点走査で誤拒否 0 を確認した（D-21）。

全体は **84 passed**（既存 74 ＋ 新規 10、既存の期待値は維持。鍵を読むだけでは作らなくなったため鍵の試験 1 件は
`ensure_seal_key` で作成するよう変更）、ruff・`tsc`・`npm test`（7）・`npm run build` も成功。実 Optimized は本ホストで実行できない。

### 7.2 既知の制約（新たに生じるもの）

* 復元時間は保存位置までの再演算に比例する（本ホスト：row 3 で 0.24 秒、normal 終端 1.73 秒、full_tour 終端 3.85 秒。
  [`restore-timing.json`](qa2/recheck/restore-timing.json)）。チェックポイントは計算を省く手段ではなく「検証済みの位置からの再開」になる。
  実データ接続では入力の保存が前提になる（範囲外）。
* 前のプロセスが残した自動チェックポイントはシーク基点に使わない（メモリ上の指紋が無いため）。復元後に保存位置より前へ
  シークするとエポック先頭から再演算する。
* 壊れた鍵は保存時に作り直すため、旧鍵で封印した保存はすべて受理されなくなる（拒否であって受理ではない）。

## 8. `0fa389f` の独立再監査（NO-GO）への対応

再監査（[miosync-masa/NSAD-Control#6](https://github.com/miosync-masa/NSAD-Control/pull/6)、HEAD `0fa389f`）で C01（row 3）・初回の鍵作成の中断・
実際の自動保存失敗の解消が確認された。残った追加 Major（後方シーク直後の正規保存を復元できない）を直した。§1〜§7 の記録・証拠は残したまま追記する。
NSAD 本体・数学・閾値・wheel ピンは変更していない。

| ID | 再監査の指摘 | 修正 | 回帰試験 | `0fa389f` → 修正後 |
|---|---|---|---|---|
| **追加 Major** | 行 310 まで進めて 250 へ戻ると、保存は 200・一覧にも載るが、復元は 400「the control log does not end at the checkpointed position」。制御ログに残る旧リビジョンの行 310 を保存位置 250 と比べて拒否（QA #2 の `66b91a6` で導入、`21d2551` でも同じ） | 制御ログを位置ではなく**履歴**として検査：番号が欠けない、リビジョンは戻らず保存時のリビジョンを超えない、同一リビジョン内で行が戻らない、最後の記録が保存位置以下。旧リビジョンの記録は保存位置を超えてよい（D-23）。状態・タイムラインの真正性の検査（封印・位置・履歴集計・再演算照合）は変更なし | `test_a_save_right_after_a_backward_seek_restores_in_this_and_a_new_runner`（HTTP、310→250 で保存、同じランナーと別のランナーで復元 200、行 320 まで継続して稼働セッションと一致）、`test_a_control_log_that_is_not_this_sessions_history_is_refused`（最新リビジョンが保存位置を超える／リビジョンが戻る／同一リビジョン内で行が戻る／保存より後のリビジョン／行が整数でない／番号の欠け：6 種を再封印しても 400） | 310→250 の保存の復元 **400** → **200**（前進 250・311 へ前進の保存は前後とも 200） |

### 8.1 実行（Standard、本ホスト）

| ハーネス | 結果 | 証拠 |
|---|---|---|
| `probe_rewind.py`（PR #6、無変更） | `0fa389f`：250 前進 200・310→250 **400**・311 前進 200（指摘を再現）。修正後：**3 件とも 200**、復元後のタイムラインは保存前と同一 | [`before-0fa389f-rewind-standard.json`](qa2/replay-recheck/before-0fa389f-rewind-standard.json)、[`after-rewind-standard.json`](qa2/replay-recheck/after-rewind-standard.json) |
| `scripts/qa2_rewind_scan.py`（追加） | 7 シナリオで前進・後方シーク（自動保存の基点あり／なし、行 0 へ、連続した後方シーク、前のヘッドを越える前進、途絶操作をまたぐ後方シーク）を繰り返し、各操作の直後に保存→別のセッションで復元→両方を 37 行継続。**77 点（うち 63 点が前のヘッドより手前）で失敗 0**：受理、ヘッド・タイムライン・状態・制御ログが一致、継続後の行と状態も一致。同じ走査を `0fa389f` で実行すると、手前の **63 点すべて 400**（同じ理由） | [`after-rewind-scan.json`](qa2/replay-recheck/after-rewind-scan.json)、[`before-0fa389f-rewind-scan.json`](qa2/replay-recheck/before-0fa389f-rewind-scan.json) |
| `probe.py`（PR #6、無変更、PR #2 の `operations.py`） | exit 0。鍵の公開前後の SIGKILL で部分的な鍵は公開されず、保存・復元 200。自動保存の実障害で失敗は行 200 に 1 回記録、head 201／201、解消後 202 まで続行。7 シナリオの終端直前の保存を SIGKILL 後の別プロセスで復元（ハッシュシード 11／29）、途絶操作と継続も一致。復元時間は他の走査と並行して測ったため参考値 | [`after-probe-standard.json`](qa2/replay-recheck/after-probe-standard.json) |
| `scripts/qa2_replay_scan.py` | 修正後も 7 シナリオ・**152 点で不一致・誤拒否 0**（前進で作った保存の受理は変わらない） | [`after-replay-scan.json`](qa2/replay-recheck/after-replay-scan.json) |

今回の変更は復元時の制御ログ検査だけで、観測値の算出経路（両エンジン・前処理・アダプター）とフロントエンドは変更していない。
そのため `matrix.py`・`browser.cjs` は §7.1 の結果（92,445 比較一致、ページエラー 0）から変わらないと判断し、再実行していない。

全体は **91 passed**（既存 84 ＋ 新規 7、既存の期待値は変更なし）、ruff 通過。実 Optimized は本ホストで実行できない（`probe_rewind.py` は
実行経路の確認で停止する）。

### 8.2 既知の制約

* 復元後の制御ログには、保存前に破棄されたリビジョンの記録も操作履歴として残る（後方シーク後の稼働セッションと同じ）。
  台本保存の重複を防ぐ判定（`_has_scripted`）もこの履歴を見る挙動のまま変更していない。

## 9. `5905371` の独立再監査（NO-GO、[miosync-masa/NSAD-Control#7](https://github.com/miosync-masa/NSAD-Control/pull/7)）への対応 — 状態遷移モデルと不変条件による整備

再監査（PR #7、HEAD `5905371`）で手動保存（310→250）の同一・別プロセス復元が解消された一方、`checkpoint_restart` で行 360 の初回台本保存を復元→行 700→行 380 へ後方シークした際に再演算途中で生成される新しい台本保存（リビジョン 2・行 360、制御ログ末尾は旧リビジョン 1・行 700）が HTTP 400 で拒否される残存 Major が報告された。

単一事象への個別パッチではなく、状態空間・状態遷移・不変条件（I-1〜I-8）を [`docs/state_transition_model.md`](../state_transition_model.md) として定式化し、実装と状態機械／Stateful Property-Based Testing（[`backend/tests/test_state_machine_properties.py`](../../backend/tests/test_state_machine_properties.py)、[`scripts/qa2_state_machine_scan.py`](../../scripts/qa2_state_machine_scan.py)）を統合した。§1〜§8 の記録・証拠は変更せず本節を追記する。NSAD 本体・数学・閾値・wheel ピン・観測アダプター・フロントエンド・依存ロックはバイト単位で無変更。

| 項目 | 内容 | 主な変更 | 修正前 `5905371` → 修正後 |
|---|---|---|---|
| **残存 Major（シーク途中の台本保存）** | 制御ログを疎なイベント列として定式化（I-4〜I-6）。現在リビジョン（`entry.rev == manifest.rev`）のログが 0 件でも正規として受理し、保存位置上限（`0 <= row <= next_row`）は現在リビジョンの項目にのみ適用。過去リビジョン（`entry.rev < manifest.rev`）は有限終端到達時（`rows + 1`）を含む `0 <= row <= rows + 1` を保持 | `session.py`（`_verify_control_log`）、[`docs/state_transition_model.md`](../state_transition_model.md)、`design_decisions.md`（D-24）、`api_contract.md` | PR #7 `probe.py`（無変更）`scripted` 同一／別プロセス：**400／400** → **200／200**（接頭辞・制御ログ接頭辞・行 720 までの継続観測とも完全一致） |
| **途中保存の即時公開** | `Runner.seek`（通常完了および例外経路）と `Runner._pump`（例外経路）でも `self._refresh_checkpoints()` を呼び、シーク再演算中に生成された台本保存を追加の手動保存なしに即座に `GET /api/checkpoints` と `status` に反映 | `runner.py`（`seek`、`_pump`） | `POST /api/session/seek` 直後の `GET /api/checkpoints` で台本保存が未掲載 → **即時掲載** |
| **終端・リビジョン・種別境界の強化** | ① `finished` 到達後の新規途絶開始 `set_comm_loss(True)` を 400 拒否（開いている途絶の閉鎖 `False` は許容） ② `RevisionCounter` を `state/revision.json` 欠損時も既存チェックポイントの最大 `rev` 以上に下限固定し、起点ログ（`session_started` / `restored`）に実発番値を刻印 ③ `SESSION_FILES`（`manual` / `scripted`）と `HOST_FILES`（`auto`）の `kind` 混用拒否、行 0 保存時の未入力メンバー位置照合、同一マイクロ秒保存の ID 衝突回避 | `session.py`、`checkpoints.py` | `finished` で `speed` 変更→後方シーク→保存→復元、および `revision.json` 欠損後の復元→再保存→復元とも **200**；再封印した 15 種の制御ログ・種別・メンバー改ざんはすべて **400**（稼働状態不変） |

### 9.1 独立監査ハーネス・状態遷移走査の実行結果（Standard、本ホスト）

証拠ファイルは [`qa2/state-machine/`](qa2/state-machine)。

| ハーネス／試験 | 結果 | 証拠 |
|---|---|---|
| PR #7 `audit/control-log-recheck/probe.py`（無変更、修正前 `5905371`） | `manual` 200／200、`scripted` **400／400**（`the control log does not end at the checkpointed position`）を再現 | [`before-5905371-control-log-standard.json`](qa2/state-machine/before-5905371-control-log-standard.json) |
| PR #7 `audit/control-log-recheck/probe.py`（無変更、修正後） | `manual` **200／200**、`scripted` **200／200**（`PYTHONHASHSEED` 11→29・`SIGKILL` 後の別プロセス復元および行 720 までの継続一致） | [`after-control-log-standard.json`](qa2/state-machine/after-control-log-standard.json) |
| `backend/tests/test_state_machine_properties.py`（新規 11 件、全体 **102 passed**） | 参照状態機械 `ReferenceControlStateMachine` により 7 シナリオ全体で前進・後退・連続シーク、`play`/`pause`/`speed`、`finished` 到達後の操作と巻戻し、途絶・復旧、未知タグ `HOLD`、手動・途中台本（複数保存点を含む）・内部自動保存、反復復元・`SIGKILL` 別プロセス復元、保存失敗注入、再封印 15 種改ざん拒否を双方向検証 | CI / pytest（既存 91 ＋ 新規 11 ＝ **102 passed**、フロントエンド **7 passed**＋build、Ruff・`pip check` 合格） |
| `scripts/qa2_state_machine_scan.py`（新規、7 シナリオ全走査） | 130 遷移、手動保存 37 点・途中台本保存 3 点（うち現リビジョンログ 0 件の疎履歴保存 1 点）・内部自動保存 63 点すべて正規復元成功、再封印改ざん 6 種すべて 400・稼働状態不変、**失敗 0** | [`after-state-machine-scan.json`](qa2/state-machine/after-state-machine-scan.json) |
| `scripts/qa2_rewind_scan.py` / `scripts/qa2_replay_scan.py 61` / PR #6 `probe_rewind.py`（無変更） | 後方シーク 77 点（旧ヘッドより手前 63 点）失敗 **0**；前進・途絶・継続 152 点失敗 **0**；310→250 を含む 3 条件すべて **200** | [`after-rewind-scan.json`](qa2/state-machine/after-rewind-scan.json)、[`after-replay-scan.json`](qa2/state-machine/after-replay-scan.json)、[`after-probe-rewind-standard.json`](qa2/state-machine/after-probe-rewind-standard.json) |
| PR #4 `operations.py`（無変更）・PR #5 `closure.py`（互換 4 行）・PR #6 `probe.py`（無変更）・`qa2_resealed_mix.py` | 混在 8 種（未封印・再封印とも）・行 3 別系列 CORE 再封印・マニフェスト異常 6 種すべて **400**（稼働状態不変）、旧リビジョン 6 操作 **409**、初回鍵生成 `SIGKILL`・実ファイル障害での自動保存失敗回復・7 シナリオ別プロセス復元すべて合格 | [`after-reaudit-operations-standard.json`](qa2/state-machine/after-reaudit-operations-standard.json)、[`after-closure-standard-compat.json`](qa2/state-machine/after-closure-standard-compat.json)、[`after-replay-probe-standard.json`](qa2/state-machine/after-replay-probe-standard.json)、[`after-resealed-mixes.json`](qa2/state-machine/after-resealed-mixes.json) |
| PR #2 `oracle.py`（無変更、7 シナリオ公開 API 数値オラクル） | 7 シナリオ・**7,707 レコード・92,445 比較、不一致 0** | [`after-oracle-standard.json`](qa2/state-machine/after-oracle-standard.json) |

実 Optimized 経路は適格 CPU（AMD EPYC 9V74）を備えた独立再監査環境での確認対象とする（本ホストは Intel Xeon のため Standard で検証。観測アダプター・NSAD wheel ピン・依存ロックは `5905371` と完全バイト一致）。

## 10. `7c72fc9` の独立再監査（NO-GO、[miosync-masa/NSAD-Control#9](https://github.com/miosync-masa/NSAD-Control/pull/9)）への対応 — 発番ファイル欠損時の未保存リビジョン追い越し（I-3）

再監査（PR #9、HEAD `7c72fc9`）で、PR #7 の台本保存拒否解消・途中保存即時公開・状態機械走査 130 遷移（Standard／実 Optimized 双方で失敗 0）・数値オラクル 92,445 比較不一致 0 が確認された一方、保存領域で `rev=0` 保存後に**未保存の `rev=1`** を発行して停止し `state/revision.json` を削除すると、保存済み最大 `rev=0` のみから再開して復元時に `rev=1` を再発行する残存 Major（I-3）が報告された。

§1〜§9 の記録・証拠は変更せず本節を追記する。NSAD 本体・数学・閾値・wheel ピン・観測アダプター・フロントエンド・依存ロックは引き続き無変更。

| 項目 | 原因と修正 | 主な変更 | PR #9 `revision_recovery.py`（無変更）：`7c72fc9` → 修正後 |
|---|---|---|---|
| **残存 Major（I-3：発番ファイル欠損時の未保存リビジョン再使用）** | `state/revision.json` が存在しない場合に「完全新規の保存領域（`state/`・`checkpoints/`・`sessions/` のいずれも未作成 → 初回 `0`）」と「既使用の保存領域で発番ファイルが失われた状態」を区別していなかった。既使用の保存領域での欠損・破損・型不正（真偽値・負値）・保存済みマニフェスト（`checkpoints/` および `sessions/*/auto/`）未満への逆行はすべて破損時と同等に扱い、マイクロ秒時計・保存領域最大 `mtime`・保存済み最大 `rev` の上界を `fsync` 永続化してから次の番号を発番する（D-25） | `session.py`（`RevisionCounter`）、`docs/state_transition_model.md`（I-3）、`design_decisions.md`（D-25）、`api_contract.md` | `missing` 条件：復元 `rev=1` 再発行・WS `reset` なし（不一致 **35 行**）・旧 `rev=1` 速度変更 **200（8→32）** → 復元 `rev` 時計下限超え・WS **`reset`（`keep_until=0, control_keep_until=0`、不一致 0 行）**・旧 `rev=1` 速度変更 **409（8 のまま）** |

### 10.1 実行結果（Standard、本ホスト）

| ハーネス／試験 | 結果 | 証拠 |
|---|---|---|
| PR #9 `audit/state-model-recheck/revision_recovery.py`（無変更、修正前 `7c72fc9`） | `intact` は不一致 0・旧操作 409；`missing` は `restored_revision=1`、WS `reset` なし・不一致 **35 行（行 20〜54）**、旧操作 **200** を再現 | [`before-7c72fc9-revision-recovery-standard.json`](qa2/state-machine/before-7c72fc9-revision-recovery-standard.json) |
| PR #9 `audit/state-model-recheck/revision_recovery.py`（無変更、修正後） | `intact`・`missing` とも WS **`reset`（`keep_until=0, control_keep_until=0`）・不一致 0 行**、旧 `rev=1` 速度変更 **409（速度 8.0 維持）**、復元タイムライン SHA-256 完全一致 | [`after-revision-recovery-standard.json`](qa2/state-machine/after-revision-recovery-standard.json) |
| PR #9 `audit/state-model-recheck/publication.py`（無変更、修正後） | 手動保存 0 回で後方シーク直後に新しい行 360 台本保存がシーク応答・`GET /api/session`・`GET /api/checkpoints` の全一覧へ即時掲載 | [`after-publication-standard.json`](qa2/state-machine/after-publication-standard.json) |
| `backend/tests/test_state_machine_properties.py`（全 **103 passed**） | 別プロセス（`SIGKILL`＋`state/revision.json` 削除＋実 WebSocket 再接続＋6 操作すべて 409）試験および連続欠損・破損・真偽値・負値・逆行に対する単調増加プロパティ試験を追加（既存 91 ＋ 状態機械 12 ＝ **103 passed**） | CI / pytest |
| `scripts/qa2_state_machine_scan.py`（Phase 4 追加） | 130 遷移＋3 種全チェックポイント正規復元＋再封印改ざん 6 種 400＋未保存リビジョン発行後の `revision.json` 欠損復旧（WS `reset`・旧操作 409）、**失敗 0** | [`after-state-machine-scan.json`](qa2/state-machine/after-state-machine-scan.json) |

## 11. `fcccdb2` の独立再監査（NO-GO、[miosync-masa/NSAD-Control#10](https://github.com/miosync-masa/NSAD-Control/pull/10)）への対応 — 発番記録を信頼できる場合だけ復旧するフェイルクローズ方針への I-3 改訂

再監査（PR #10、HEAD `fcccdb2`）において、単発欠損（PR #9）・台本保存（PR #7）・状態機械走査 130 遷移・数値オラクル 92,445 比較・Chromium 7 シナリオのすべてが Standard／実 Optimized 双方で合格した一方、保存領域内のファイル（`state/checkpoint-seal.key`）に未来の `mtime`（+1 時間）が残ったまま新しい保存を作らず `state/revision.json` の欠損が 2 回連続すると、両方の復旧が同じ `anchor_mtime_us + 1` を払い出して衝突することが示された。

これを受け、I-3 の設計方針を**「発番記録 `state/revision.json` を信頼できる場合だけ復旧する（フェイルクローズ）」**へ改訂した（D-26）。§1〜§10 の記録は履歴として残し本節を追記する。NSAD 本体・wheel ピン・封印（`checkpoints.py`）・台本保存ロジックは一切変更していない。

| 項目 | 改訂内容 | 主な変更 | PR #10 条件での挙動 |
|---|---|---|---|
| **I-3 改訂（時刻合成の廃止とフェイルクローズ停止）** | 未使用の新規保存領域のみ初回 `0` を発番し `state/.revision-initialized` と `state/revision.json` を `fsync` 永続化。使用済みの保存領域で `state/revision.json` の**欠損（`MISSING`）・破損／型不正（`CORRUPTED`）・検出可能な巻き戻り（`ROLLED_BACK`）**があれば、時刻や `mtime` から番号を合成せず、既存保存物をディスク上で無変更のまま保全し、全変更 POST 操作を HTTP 409（`RevisionStateError`）で拒否する | `session.py`（`RevisionCounter`・`RevisionStateError`）、`runner.py`、`app.py`、`docs/state_transition_model.md`（I-3）、`design_decisions.md`（D-26）、`api_contract.md` | 連続欠損（現在 `mtime`／+1 時間未来 `mtime` とも）：**新規リビジョン発番 0 件**、復元・開始・速度変更等の全操作 **HTTP 409**、`revision.json` 偽造なし、`checkpoint-seal.key`・`checkpoints/*` のバイト列および `mtime` 完全保持 |
| **復旧不能理由の表示と UI ロックアウト** | `GET /api/system`・`GET /api/session`・WebSocket `status` に `revision_state`（`healthy`, `status`, `last_rev`, `recorded_max_rev`, `reason`）を追加し、不信時は画面上部の警報バナーと Panel G（SYSTEM INTEGRITY）に理由を表示して全操作・復元ボタンを無効化 | `frontend/src/types.ts`、`App.tsx`、`Controls.tsx`、`Integrity.tsx`、`styles.css` | `revision_state.healthy == false` 時に理由を即時表示・操作ボタン無効化；健全時（`healthy == true`）の既存画面・7 シナリオ表示は無変更 |
| **健全な発番記録での別プロセス復元維持** | `state/revision.json` が健全な保存領域では、複数回の `SIGKILL` 再起動・未保存リビジョン発行後の別プロセス復元でも単調増加（`0 → 1 → 2`）を維持し、旧リビジョンの WebSocket 再接続を行 0 から全件再同期（`keep_until = 0, control_keep_until = 0`）、旧リビジョン指定操作を HTTP 409 で拒否 | `backend/tests/test_state_machine_properties.py`、`scripts/qa2_state_machine_scan.py` | 健全対照：復元 **HTTP 200**、WS `reset`（不一致 **0 行**）、旧操作 **HTTP 409** |

### 11.1 検証結果（Standard、本ホスト）

| 検証項目 | 結果 | 証拠 |
|---|---|---|
| PR #10 連続欠損条件（現在 `mtime`／+1 時間未来 `mtime`、2 回連続 `SIGKILL` 再起動）＋健全対照 | 連続欠損の両条件とも発番 **0 件**・全操作 **HTTP 409**・既存保存物の SHA-256／`mtime` 完全一致；健全対照は 2 回再起動復元 `[1, 2]`・WS `keep_until=0, control_keep_until=0`（不一致 **0 行**）・旧操作 **HTTP 409** | [`after-pr10-fail-closed-standard.json`](qa2/state-machine/after-pr10-fail-closed-standard.json) |
| `scripts/qa2_state_machine_scan.py`（7 シナリオ状態機械走査＋健全再起動＋欠損／破損／巻き戻りフェイルクローズ） | 130 遷移、3 種全チェックポイント正規復元、再封印改ざん 6 種 400、健全再起動 WS 全件再同期 1 件、欠損（未来 `mtime` 2 回再起動）・破損・巻き戻りフェイルクローズ 4 件すべて合格、**失敗 0** | [`after-state-machine-scan.json`](qa2/state-machine/after-state-machine-scan.json) |
| バックエンド・フロントエンド全試験および過去監査非回帰 | バックエンド **105 passed**（既存 91 ＋ 状態機械・I-3 フェイルクローズ 14）、フロントエンド **7 passed**＋`tsc && vite build`、Ruff・`pip check`、PR #7 `probe.py`（`manual`・`scripted` 同一／別プロセスとも **200／200**）合格 | CI / pytest / vitest |

## 12. `556b346` の独立再監査（NO-GO、[miosync-masa/NSAD-Control#11](https://github.com/miosync-masa/NSAD-Control/pull/11)）への対応 — 停止状態での完全読み取り専用起動（保存領域全体の差分ゼロ）

再監査（PR #11、HEAD `556b346`）において、発番記録の欠損・破損・巻き戻り時の再発番停止と全 9 操作の 409 拒否、1280 幅 Chromium での停止画面・ボタン無効化（クリック時 POST 0 件）、健全な発番記録での手動／台本保存の別プロセス復元・全件再同期・旧 6 操作 409 拒否、および製品差分範囲（固定 wheel・ピン・`observer.py`・`checkpoints.py`・`Session` クラス構文木一致）が Standard／実 Optimized 双方で合格した一方、`state/revision.json` の欠損と既存の封印鍵 `state/checkpoint-seal.key` の破損（16 バイト）を同時に模擬した起動で、`Runner.__init__` が無条件に `ensure_seal_key` を実行したため破損鍵が `.damaged-*` へ退避され新しい鍵が生成される残存 Major が報告された。

これを受け、起動順序を**「起動はまず読み取りだけを行い、発番記録が信頼できる（`revisions.healthy == True`）と判定した後にだけ、ディレクトリの作成・一時ファイル／ステージングの掃除・封印鍵の準備および破損鍵退避を行う。停止時は診断画面のみを提供し、保存領域では作成・削除・移動を一切行わない」**構成へ改めた（D-27）。§1〜§11 の記録はそのまま残し本節を追記する。NSAD 本体・wheel ピン・封印（`checkpoints.py`）・`Session` クラス（台本保存を含む）・フロントエンドは無変更。

| 項目 | 修正内容 | 主な変更 | PR #11 `probe.py`（無変更）：`556b346` → 修正後 |
|---|---|---|---|
| **停止状態での起動時読み取り専用化（保存領域全体の差分ゼロ）** | `create_app` の無条件 `storage.mkdir`、`RevisionCounter` 検査時の一時ファイル削除、`Runner.__init__` の `remove_stale_staging` および `ensure_seal_key` をすべて `self.revisions.healthy == True` の判定後へ移動。停止状態（`MISSING` / `CORRUPTED` / `ROLLED_BACK`）では保存領域に対する作成・削除・移動を一切行わない | `app.py`、`runner.py`、`session.py`（`RevisionCounter`）、`docs/state_transition_model.md`（I-3）、`design_decisions.md`（D-27）、`api_contract.md` | `missing_with_damaged_key`：16B 鍵が `.damaged-*` へ移動し 32B 新規鍵を作成 → **`artifact_changes == {}`（SHA-256・サイズ・モード・`mtime` とも完全一致、差分ゼロ）**。他の全異常条件（`missing`・`missing_future_mtime`・`corrupted`・`rolled_back`）もすべて `artifact_changes == {}` |

### 12.1 検証結果（Standard、本ホスト）

| 検証項目 | 結果 | 証拠 |
|---|---|---|
| PR #11 `audit/pr8-556b346/probe.py`＋`stop.cjs`（無変更、実 Chromium 併用） | `healthy`（手動・台本とも別プロセス復元 200・WS 0 から全件再送・旧 6 操作 409）および `unhealthy` 全 5 条件（`missing` 2 回・`missing_future_mtime` 2 回・`corrupted`・`rolled_back`・`missing_with_damaged_key`）すべてで **`artifact_changes == {}`（保存領域差分ゼロ）**、全 9 操作 409、Chromium POST 0 件 | [`after-pr11-read-only-stop-standard.json`](qa2/state-machine/after-pr11-read-only-stop-standard.json) |
| PR #11 `audit/pr8-556b346/verify_scope.py`（無変更） | `fcccdb2..HEAD` で固定 wheel・ピン・`checkpoints.py`・`observer.py`・`scenarios.py` 等 9 パス完全バイト一致、`Session` クラス AST 完全一致 | `session_class_ast_equal: true` |
| バックエンド・フロントエンド全試験 | 複合障害（欠損／破損／巻き戻り × 16B 破損鍵／鍵欠損 × 未完一時ファイル／ステージング残存）で保存領域全エントリ（ディレクトリ・ファイル）差分ゼロを検証する別プロセス試験 4 条件を追加、バックエンド **109 passed**、フロントエンド **7 passed**＋build、Ruff・`pip check` 合格 | CI / pytest |
