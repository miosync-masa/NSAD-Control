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
