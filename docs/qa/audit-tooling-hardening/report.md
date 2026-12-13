# 独立監査基盤の判定導出・CLI 契約整合・承認範囲最小化（PR #25 F01〜F03 閉鎖報告）

| 項目 | 内容 |
|---|---|
| 対象リポジトリ / PR | `miosync-masa/NSAD-Control` — PR #25（ブランチ `fix/audit-summarizers-and-cli-contracts`） |
| 分岐基準 `main` | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 前回レビュー対象 HEAD | 初回 `62af1c1edf04783f002dee2dbaa3d61b2428662c`（Codex P1/P2 指摘）→ `1699ae85a2c799f220cf607fef5b3b852ced3733`（独立差分レビュー F01〜F03 指摘） |
| 統合確認済最新 `main` / 正式タグ | `7ce2dfb58adc5981b53619c812fe867c3b006e3d`（正式タグ `control-p3.1-stage2`、3-way マージ競合 0・Stage 2 監査証拠 86/86 SHA-256 一致・Stage 2 監査器 251/251 合格） |
| 承認可能経路（最小化後） | **`Standard` のみ**（`GO` 時の `approved_routes` は常に `["Standard"]`；実 `Optimized` 独立監査の承認機能は対象外） |
| 保護対象の変更有無 | 過去の監査証拠（`docs/qa/independent-control-p1-1/`, `docs/qa/independent-control-p2/`）・Stage 2 監査証拠 86 件・正式タグ `control-p3.1-stage2`・開発者証拠・固定 wheel 84 ファイル・製品コードとも **差分 0** |
| 機械可読検証結果 | [`docs/qa/audit-tooling-hardening/evidence.json`](evidence.json) |
| 監査器自己検証スイート | [`audit/test_summarizer_contracts.py`](../../../audit/test_summarizer_contracts.py)（**130 試験・全件合格**＝旧 102 試験契約維持＋F01〜F03・実 CLI 25 件比較 28 試験） |

---

## 1. 経緯と閉鎖対象（Codex P1/P2 の維持 ＋ 独立レビュー F01〜F03 の閉鎖）

PR #21（Control-P1.1）および PR #23（Control-P2）の `summarize.py` に存在した固定 `GO`・終了コード `0` ハードコードおよび README CLI 乖離を修正する PR #25 において、以下の 2 段階の独立レビュー指摘が確認された。

1. **Codex レビュー指摘（`62af1c1` → `1699ae8` で修正済・本修正でも完全維持）**：
   - **P1**：CPU 適格性・`execution_info` 取得・開発者提出 `Optimized` 実測だけでは `approved_routes` に `"Optimized"` を追加せず、`--require-route Optimized` 指定時は非 `GO`・非ゼロ終了コードとする。
   - **P2**：辞書・リスト内部についても `bool` と `int`・`int` と `float`・ネスト不正型・欠損／余分キー・不正配列要素・非有限 JSON 定数を再帰的に厳格検査する。
2. **最終独立差分レビュー指摘（`1699ae8` で NO-GO → 本修正で閉鎖）**：
   - **F01（独立証拠の来歴と内容の分離／承認範囲の最小化）**：`1699ae8` が追加した `--optimized-raw-dir` はディレクトリ非別名性とファイル SHA-256 非一致のみで独立性を判定していたため、JSON の再整形や一部改変で容易に迂回でき、独立実行主体の来歴を証明できていなかった。PR #25 の本来の目的に戻し、P1.1／P2 集計器の承認対象を `Standard` 経路のみに最小化して `--optimized-raw-dir` による `Optimized` 承認経路を撤去する。
   - **F02（`Standard` 経路証拠の必須化と補完・上書き禁止）**：`1699ae8` では `pr15`〜`pr17` のケース別 `*_execution_paths` 欠損、`qa_abcde` の `phase2_operational_summary.execution_path` 欠損、`matrix` の `actual_route`／`eligible_route` 検査項目欠損、および `optional_keys=("route",)` による不要 `"route"` 混入が見逃されていた。また非経路ゲート失敗時にも `Standard.independent_audit_completed` が `true` となり、`--optimized-raw-dir` 指定時に `qa_d3` の明示的 `false` を `true` へ上書きし、P1.1 で不在の `qa_d3` を既定値で補完していた。
   - **F03（固定 wheel 実 CLI の修正）**：`1699ae8` の `audit/control-p2/probe_p2_auxiliary.py routes` が固定 wheel に存在しない `NSADStreamingEngine.from_reference`／`ContextConditionedNSADEngine.from_reference` を呼び出しており、単体試験が `subprocess.run` をモックしていたため実 CLI クラッシュを検出できていなかった。

---

## 2. F01〜F03 の修正設計と反例前後比較

### 2.1 F01：独立証拠の来歴と内容の分離（`Standard` 専用承認範囲）

- **構造的 `Standard` 限定**：[`audit/verdict_gate.py`](../../../audit/verdict_gate.py) の `AuditGateRunner.derive_verdict` に構造ガードを設け、`approved_routes` に `"Standard"` 以外が含まれた場合は例外で拒否する。P1.1／P2 両 `summarize.py` の `GO` 時 `approved_routes` は常に `["Standard"]`（非 `GO` 時は `[]`）となる。
- **`--optimized-raw-dir` 承認経路の撤去**：CLI 引数パーサ互換のため `--optimized-raw-dir` オプション自体は受け付けるが、指定された場合は内容・パス・ハッシュを問わず必須ゲート `p11.unsupported_optimized_approval_option`／`p2.unsupported_optimized_approval_option` が `EvidenceSchemaError` を送出し、必ず **`INDETERMINATE`（終了コード `2`・`approved_routes: []`）** でフェイルクローズする。
- **`--require-route Optimized` の扱い**：常に未実施必須項目（`p11.real_optimized_route`／`p2.real_optimized_route`）として **`INDETERMINATE`（終了コード `2`・`approved_routes: []`）** を返す。
- **診断情報の非昇格と非主張**：CPU／実行環境適格性、Core／Phase 2 の `execution_info` 経路選択、および開発者提出 EPYC `Optimized` 記録との整合性は診断情報としてのみ保持し、独立監査完了へ一切昇格させない。ファイル名・ディレクトリ名・バイト SHA-256・正規化 JSON ハッシュのみでは独立実行主体の来歴を証明できないことを仕様・コード・README に明記した。

### 2.2 F02：`Standard` 経路証拠のケース別必須化・分離導出・非補完

現在承認対象となる `Standard` 経路について、NSAD エンジンを駆動する経路依存の必須ゲートと必須フィールドをすべて列挙・強制した。

- **Control-P1.1 の経路依存必須ゲート（計 9 ゲート）**：
  1. `p11.d33_a03_baseline_repro`（`ext4-crashmodel-before-6bd3a3f-Standard.json`：`route == "Standard"`）
  2. `p11.d33_a03_candidate_crashmodel`（`ext4-crashmodel-after-de811a4-Standard.json`：`route == "Standard"`）
  3. `p11.dev_probe_standard`（`ext4-dev-control-p11-Standard.json`：`requested_route == "Standard"`、および `publication_sigkill_and_contender.execution_paths`・`bootstrap_sigkill_and_contender.execution_paths` が `{"core": "Standard", "phase2": "Standard"}`）
  4. `p11.historical_pr15_to_17`（`ext4-pr15/16/17-Standard.json`：トップレベル `route == "Standard"` に加え、`pr15` 全 3 ケースの `execution_paths`／`worker_execution_paths`／`recovery_execution_paths`／`recovered_execution_paths`、`pr16` 全 3 ケースの `execution_paths`／`owner_execution_paths`、`pr17` 全 3 ケースの `execution_paths` をケース別に必須検査）
  5. `p11.state_machine_130`（`ext4-state-Standard.json`：`routes == {"core": "Standard", "phase2": "Standard"}`）
  6. `p11.concurrent_publication`（`ext4-concurrent-Standard.json`：`route == "Standard"`）
  7. `p11.numeric_oracle_92445`（`ext4-matrix-Standard.json`：`route == "Standard"`、および全 7 シナリオ `baseline`／`candidate` 双方の `checks.actual_route == 2`・`checks.eligible_route == 2`）
  8. `p11.chromium_7_scenarios`（`ext4-browser-Standard.json`：`route == "Standard"`）
  9. `p11.stop_missing_chromium`（`ext4-stop-missing-Standard.json`：`route == "Standard"` および `actual_seed_paths == {"core": "Standard", "phase2": "Standard"}`）
- **Control-P2 の経路依存必須ゲート（計 10 ゲート）**：
  1. `p2.qa_c_causal_c5_tags`（`qa_abcde_independent_alibaba.json`：`phase2_operational_summary.execution_path == "Standard"` および `execution_reason`）
  2. `p2.qa_d1_core_only_oracles`（`qa_d1_core_cli_oracle.json`：`execution_path == "Standard"`・`checks_by_category.terminal_execution_path == 1`、`qa_d1_verify_alibaba_core.json`：`route == "Standard"`）
  3. `p2.qa_d2_tagged_wheel_oracles`（`qa_d2_pr2_fixed_projection.json`：`routes`・`checks.{control_execution_routes==1, execution_route==2}`、`qa_d2_f3_http_wheel_oracle.json`：`route`・`actual_engine_routes`・`checks_by_category.{core_execution_route==1, phase2_execution_route==1}`）
  4. `p2.qa_e_counterfactual_tag_swap`（`qa_e_control_r3_pairs.json`：全 6 対 `pairs[i].paths == {"core": "Standard", "phase2": "Standard"}`）
  5. `p2.qa_f3_h_midpoint_restore_and_http`（`qa_f3_h_http_and_perf.json`：`route == "Standard"`）
  6. `p2.qa_i_synthetic_matrix`（`qa_i_synthetic_matrix.json`：`route == "Standard"`・全 7 シナリオ両側 `checks.{actual_route==2, eligible_route==2}`）
  7. `p2.qa_i_synthetic_browser`（`qa_i_synthetic_browser.json`：`route == "Standard"`）
  8. `p2.qa_i_state_machine`（`qa_i_state_machine.json`：`routes == {"core": "Standard", "phase2": "Standard"}`）
  9. `p2.qa_i_control_p11`（`qa_i_control_p11.json`：`requested_route` および 2 セクションの `execution_paths`）
  10. `p2.qa_i_historical_pr15_to_17`（`qa_i_pr15.json`, `qa_i_pr16.json`, `qa_i_pr17.json`：トップレベル `route`＋全 9 ケースのケース別 `*_execution_paths`）
- **欠損と矛盾の厳格分離・分離導出・非上書き**：
  - 必須経路フィールドの欠損・型不正・未知キー混入 → **`INDETERMINATE`（終了コード `2`）**。
  - 経路フィールドの不一致（`"Optimized"` 混入や片系フォールバック）・`qa_d3` における適格性と `execution_info.path` の矛盾 → **`NO-GO`（終了コード `1`）**。
  - `Standard.route_selection_verified_without_fallback`（全経路依存必須ゲートの `PASS`）と `Standard.independent_audit_completed`（`verdict.overall == "GO"`）を別々に導出（例：非経路ゲート失敗時は `route_selection_verified_without_fallback: true` かつ `independent_audit_completed: false`）。
  - 明示的な `false` を `true` に上書きする処理は一切存在しない。
- **過去の無変更生証拠に存在しない経路関連項目の開示と承認範囲への影響**：
  - **P1.1**：永続化・`flock`・`STORAGE_LOCKED` 等のストレージ層プローブ 12 ファイル（`ext4-view-before/after`, `ext4-independent-p11-Standard`, `ext4-r01..r03`, `ext4-rootmove`, `ext4-cp1-fault`, `ext4-cp1-conc`, `ext4-stop-locked` 等）はファイル単位の `route` フィールドを持たず、また `qa_d3_execution_routes.json` および `ext4-static-and-tests.json` は PR #21 `raw/` に存在しない。新集計器はこれらを合格値で補完せず、`Optimized_requested_on_this_host` の未記録項目を `null`（`recorded_in_raw_json: false`）のまま出力し、上記 12 ファイルへの余分な `"route"` 注入も `INDETERMINATE` で拒否する。NSAD 演算を伴う全 9 経路ゲートは明示的に `Standard` を記録しているため、`Standard` 承認（`GO`）への悪影響はない。
  - **P2**：親原本スキャン・配備敵対的試験・実 Chromium UI 再生（`qa_g_browser.json`）・ストレージ層非回帰の計 12 ファイルはファイル単位の `route` フィールドを持たない。また `qa_abcde_independent_alibaba.json` の `core_operational_summary` は固定 wheel `NSADStreamingEngine.operational_summary()` の公開仕様上 `execution_path` キーを含まず（Core の `Standard` 実行経路は `qa_d1` 2 ファイルおよび `qa_d2` 2 ファイルで検証済）、PR #23 当時の `qa_d3_execution_routes.json` は今回 F03 で追加した任意診断キー 6 項目（`cpu_model_eligible`, `runtime_environment_eligible`, `route_selected_without_fallback`, `independent_optimized_audit_completed`, `standard_control_result`, `synthetic_engine_verification`）を持たない。これらも補完せず `recorded_*: null` および `route_evidence_coverage` として明示開示した上で、全 10 経路依存必須ゲートが `Standard` 証明を満たすことを確認した。

### 2.3 F03：固定 wheel 公開 API 準拠の `probe_p2_auxiliary.py routes` 実 CLI

- 存在しない `from_reference` 呼び出しを完全撤去し、固定 wheel（`df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`）の公開 API である `core_ref = fit_frozen_reference(...)` → `core_ref.create_engine(expected_sampling_interval=10.0)` および `p2_ref = fit_context_reference(...)` → `ContextConditionedNSADEngine(p2_ref, expected_sampling_interval=10.0)` に統一した。
- 2 コンテキスト合成 fixture（`ctx_low`／`ctx_high` 各 1,100 行＝計 2,200 参照行、評価 32 行）で両エンジンを実際に適合・`process_chunk`（31 行）・`step_frame`（1 行）・`operational_summary`（`reference_sufficient == True`, `cumulative_valid_frames == 32`）・`flush` まで駆動し、`NSAD_GATE1_PATH=Optimized` と対照 `NSAD_GATE1_PATH=Standard` の双方で実 `execution_info` を取得する。
- `execution_info["environment"]` から CPU モデル適格性（`cpu_model_eligible`）と実行環境適格性（`runtime_environment_eligible`）を、`execution_info["path"]` による経路選択（`route_selected_without_fallback`）とは独立に評価し、非適格ホスト上の `Standard` フォールバックは `NOT_EXECUTED_INELIGIBLE_CPU_FALLBACK_NOT_COUNTED`（`independent_optimized_audit_completed: false`）として記録する。

**実 CLI 実行ログ対照（モックなし）**：

- 修正前（`1699ae8`）：
  `AttributeError: type object 'NSADStreamingEngine' has no attribute 'from_reference'` により `subprocess.CalledProcessError`（終了コード `1`）でクラッシュ。
- 修正後（現行 HEAD）：
  `.venv/bin/python audit/control-p2/probe_p2_auxiliary.py routes --dev-c5-json docs/qa/control-p2/alibaba_c5_replay.json --output <out.json>` が終了コード `0` で完走し、`core_reference_sufficient: true`, `phase2_reference_sufficient: true`, `core_valid_frames: 32`, `phase2_valid_frames: 32`, `standard_selected_on_both: true`, `cpu_model_eligible: false`, `runtime_environment_eligible: false`, `route_selected_without_fallback: false`, `independent_optimized_audit_completed: false` を出力し、その出力をそのまま P1.1／P2 両 `summarize.py` 実 CLI が受理することを確認した。

---

## 3. 実 CLI 判定比較 25 ケース（`1699ae8` 対 修正後）と新契約対応

全 25 ケースをモックなしの実サブプロセス CLI として `1699ae8` と修正後の双方で実行した比較結果（詳細は [`evidence.json`](evidence.json) の `cli_25_verdict_comparisons` に保存）：

| ID | CLI シナリオ | `1699ae8`（修正前） | 修正後（新契約） | 新契約との対応 |
|---|---|---|---|---|
| `CLI-01` | P1.1 無変更 `raw/` 既定実行 | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | 正当な `Standard` 受理＋不在 `qa_d3` 非補完（`null`） |
| `CLI-02` | P1.1 無変更 `raw/` ＋ `--compare-existing` | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | 過去判定との非破壊比較一致（26/26 `PASS`） |
| `CLI-03` | P2 無変更 `raw/` 既定実行 | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | 正当な `Standard` 受理（10/10 経路必須ゲート通過） |
| `CLI-04` | P2 無変更 `raw/` ＋ `--compare-existing` | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | 過去判定との非破壊比較一致（21/21 `PASS`） |
| `CLI-05` | P1.1 `--require-route Standard` | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | 明示 `Standard` 要求の受理 |
| `CLI-06` | P2 `--require-route Standard` | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | 明示 `Standard` 要求の受理 |
| `CLI-07` | P1.1 `--require-route Optimized` | `2` / `INDETERMINATE` / `[]` | `2` / `INDETERMINATE` / `[]` | F01/P1：`Optimized` 独立監査未実施 |
| `CLI-08` | P2 `--require-route Optimized` | `2` / `INDETERMINATE` / `[]` | `2` / `INDETERMINATE` / `[]` | F01/P1：`Optimized` 独立監査未実施 |
| `CLI-09` | **F01 反例**：P2 `--optimized-raw-dir <合成/再整形 JSON>` ＋ 両経路要求 | **`0` / `GO` / `["Standard", "Optimized"]`** | **`2` / `INDETERMINATE` / `[]`** | **F01 閉鎖**：`--optimized-raw-dir` 承認撤去・`false->true` 上書きゼロ |
| `CLI-10` | **F01 反例**：P1.1 `--optimized-raw-dir <合成 JSON>` ＋ 両経路要求 | **`0` / `GO` / `["Standard", "Optimized"]`** | **`2` / `INDETERMINATE` / `[]`** | **F01 閉鎖**：P1.1 でも `Optimized` 承認経路を完全撤去 |
| `CLI-11` | **F01 反例**：P2 `--optimized-raw-dir <合成 JSON>`（既定経路） | **`0` / `GO` / `["Standard", "Optimized"]`** | **`2` / `INDETERMINATE` / `[]`** | **F01 閉鎖**：オプション指定自体を未対応として `INDETERMINATE` 拒否 |
| `CLI-12` | **F01 拒否契約**：P2 `--optimized-raw-dir docs/qa/control-p2` | `1` / `NO-GO` / `[]` | `2` / `INDETERMINATE` / `[]` | **F01 閉鎖**：パス／ハッシュヒューリスティックに頼らず未対応オプション拒否 |
| `CLI-13` | **Codex P1 反例**：P2 適格 `qa_d3` ＋ 偽装完了フラグ `true`（既定実行） | `0` / `GO` / `["Standard"]` | `0` / `GO` / `["Standard"]` | Codex P1 維持：`Standard` のみ承認・`Optimized` 完了は `false` 固定 |
| `CLI-14` | **Codex P1 反例**：上記 ＋ `--require-route Optimized` | `2` / `INDETERMINATE` / `[]` | `2` / `INDETERMINATE` / `[]` | Codex P1 維持：適格 `qa_d3` でも `INDETERMINATE`（終了 `2`） |
| `CLI-15` | **F02 反例**：P2 `qa_i_pr15.json` ケース別 `execution_paths` 欠損 | **`0` / `GO` / `["Standard"]`** | **`2` / `INDETERMINATE` / `[]`** | **F02 閉鎖**：ケース別必須経路証拠欠損を `INDETERMINATE` 拒否 |
| `CLI-16` | **F02 反例**：P1.1 `ext4-pr16` `owner_execution_paths` 欠損 | **`0` / `GO` / `["Standard"]`** | **`2` / `INDETERMINATE` / `[]`** | **F02 閉鎖**：P1.1 ケース別必須経路証拠欠損を `INDETERMINATE` 拒否 |
| `CLI-17` | **F02 反例**：P2 `qa_abcde` `phase2_operational_summary.execution_path` 欠損 | **`0` / `GO` / `["Standard"]`** | **`2` / `INDETERMINATE` / `[]`** | **F02 閉鎖**：直接 wheel 評価の経路欠損を `INDETERMINATE` 拒否 |
| `CLI-18` | **F02 反例**：P2 `qa_i_synthetic_matrix` `checks.actual_route` 欠損（総和維持） | **`0` / `GO` / `["Standard"]`** | **`2` / `INDETERMINATE` / `[]`** | **F02 閉鎖**：シナリオ別経路検査カウント欠損を `INDETERMINATE` 拒否 |
| `CLI-19` | **F02 反例**：P2 `qa_g_browser.json` に余分な `"route": "Optimized"` 注入 | **`0` / `GO` / `["Standard"]`** | **`2` / `INDETERMINATE` / `[]`** | **F02 閉鎖**：`optional_keys=("route",)` 撤去により未知キー混入を拒否 |
| `CLI-20` | **F02 経路矛盾**：P2 `qa_i_pr15` `recovery_execution_paths` 片系 `"Optimized"` | `1` / `NO-GO` / `[]` | `1` / `NO-GO` / `[]` | **F02 閉鎖**：経路矛盾は `NO-GO`（終了 `1`）・`route_selection=false` |
| `CLI-21` | **F02 分離導出**：P2 非経路ゲート失敗（`qa_f1_f2_f4` `f1.passed=9`） | `1` / `NO-GO`（`audit_completed=true`） | `1` / `NO-GO`（`route_selected=true`, `audit_completed=false`） | **F02 閉鎖**：経路選択確認と独立監査完了を分離導出 |
| `CLI-22` | **Codex P2 反例**：P2 `qa_f3_h` `identity_match={"core": 1, "phase2": 1}` | `2` / `INDETERMINATE` / `[]` | `2` / `INDETERMINATE` / `[]` | Codex P2 維持：再帰的 `bool`／`int` 厳格分離 |
| `CLI-23` | P1.1 無変更 `raw/` ＋ `--require-static-tests` | `2` / `INDETERMINATE` / `[]` | `2` / `INDETERMINATE` / `[]` | 必須指定された未記録 JSON の `INDETERMINATE` 拒否 |
| `CLI-24` | **F03 反例**：モックなし実 CLI `probe_p2_auxiliary.py routes` | **`1` / クラッシュ（`from_reference` 不在）** | **`0` / `DIAGNOSTIC_OK`** | **F03 閉鎖**：固定 wheel 公開 API で実エンジン 32 行駆動・診断出力 |
| `CLI-25` | **F03→F02 連携**：`CLI-24` 実出力を P2 `summarize.py` 実 CLI へ投入 | **`2` / `INDETERMINATE`（前段クラッシュ）** | **`0` / `GO` / `["Standard"]`** | **F03+F02 閉鎖**：実 CLI 出力の診断受理と `Standard` 単独承認 |

---

## 4. 無変更生証拠の再判定・非回帰・最新 `main` 統合プレビュー

1. **P1.1／P2 無変更生証拠の再判定**：
   - Control-P1.1（`docs/qa/independent-control-p1-1/raw`，21 ファイル）：**`26 / 26 PASS` → `GO`（終了コード `0`，`approved_routes: ["Standard"]`）**。既存 `evidence.json`（SHA-256 `b8586f4e...`）無変更。
   - Control-P2（`docs/qa/independent-control-p2/raw`，27 ファイル）：**`21 / 21 PASS` → `GO`（終了コード `0`，`approved_routes: ["Standard"]`，Minor `CP2-MIN-01` 1 件）**。既存 `evidence.json`（SHA-256 `e85dc95d...`）無変更。
2. **自己検証・Stage 2 監査器・不変資産確認**：
   - PR #25 自己検証スイート [`audit/test_summarizer_contracts.py`](../../../audit/test_summarizer_contracts.py)：**`130 passed`**（旧 102 試験契約＋新規 F01〜F03・実 CLI 25 件比較 28 試験）。
   - Stage 2 監査器自己検証スイート（最新 `main` `7ce2dfb` / 正式タグ `control-p3.1-stage2` との統合プレビュー上）：**`251 passed`**。
   - 固定 wheel `vendor/nsad/lambda3_detector-0.1.1-py3-none-any.whl`：SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`・インストール済 **84 / 84 ファイル完全一致**。
   - Stage 2 監査証拠マニフェスト `docs/qa/control-p3-1/stage2-audit.sha256`：**86 / 86 ファイル OK**。

---

## 5. 将来タスク登録：実 `Optimized` 独立監査の設計要件（PR #25 では実装対象外）

将来、適格ホスト上で実 `Optimized` 経路の独立監査および自動承認を実装する場合は、単なる追加ディレクトリ指定ではなく、以下の 5 要件を満たす独立タスクとして設計する（本 PR では実装しない）：

1. **独立実行主体と証拠生成主体の来歴（`FUT-OPT-01`）**：開発者実行環境と権限的・運用的に分離された独立監査実行主体および各プローブ生成主体の来歴を、ファイル名・ディレクトリ名・内容ハッシュ以外の検証可能な実行証跡で記録すること。
2. **実行 ID・対象コミット・wheel・環境の束縛（`FUT-OPT-02`）**：単一の独立監査 `run_id` に対し、対象製品コミット SHA、固定 wheel SHA-256、監査ホスト CPU／OS／BLAS スレッド構成（`execution_info.environment`）、および生成された全 raw JSON を一貫したマニフェストで束縛すること。
3. **必須ケース全体の経路証明（`FUT-OPT-03`）**：数値オラクルだけでなく、過去の raw スキーマでファイル単位の `execution_paths` を持たなかった UI・永続化・排他プローブを含む全必須ケースについて、実バックエンドセッションの `execution_info` がフォールバックなく `"Optimized"` であったことをケース単位で証明すること。
4. **開発者証拠と独立監査証拠の役割分離（`FUT-OPT-04`）**：開発者提出の `Optimized` 実測記録は経路間整合の参照対照に限定し、独立監査証拠の入力・補完・代替として一切流用できない構造とすること。
5. **証拠の完全性と出所の真正性の区別（`FUT-OPT-05`）**：JSON スキーマ妥当性・SHA-256 完全性（integrity）と、独立監査主体が実適格機上で生成した出所の真正性（authenticity / provenance）を別層として設計・検証すること。
