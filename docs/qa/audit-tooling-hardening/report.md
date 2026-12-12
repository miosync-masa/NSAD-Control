# 独立監査基盤の判定導出・CLI 契約整合・自己検証（PR #21／PR #23 指摘対応）

| 項目 | 内容 |
|---|---|
| 対象リポジトリ | `miosync-masa/NSAD-Control` |
| 基準 `main` | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 対象監査スイート | `audit/control-p1-1/`（PR #21）・`audit/control-p2/`（PR #23） |
| 保護対象の変更有無 | 過去の監査証拠（`docs/qa/independent-control-p1-1/`, `docs/qa/independent-control-p2/`）・開発者証拠・固定 wheel・製品コード・既存試験とも **差分 0** |
| 機械可読検証結果 | [`docs/qa/audit-tooling-hardening/evidence.json`](evidence.json) |
| 監査器自己検証スイート | [`audit/test_summarizer_contracts.py`](../../../audit/test_summarizer_contracts.py)（59 試験・全件合格） |

---

## 1. 背景と問題の本質

過去の独立監査 PR #21（Control-P1.1）および PR #23（Control-P2）に同梱された集計器・再現手順には、以下の構造的欠陥が存在していた。

1. **判定と終了コードのハードコード**：
   `audit/control-p1-1/summarize.py` および `audit/control-p2/summarize.py` が、生 JSON 証拠を読み込んで集計値を転記するのみで、必須項目の合否評価を行わず `"overall": "GO"` と終了コード `0` を無条件に返していた（例：`ext4-state-Standard.json` に失敗 1 件を注入しても、`all_passed: false` を出力しながら総合判定が `GO`・終了コード `0` となっていた）。
2. **生 JSON 裏付けのない文字列の混入（Control-P1.1）**：
   旧 `audit/control-p1-1/summarize.py` は、`raw/` に静的試験 JSON が存在しない状態で `backend_pytest: "146 passed ..."` 等の固定文字列を出力していた。
3. **README 再現コマンドと実装 CLI パーサの乖離（Control-P2）**：
   - `fetch_and_scan_parent.py`：実装サブコマンド `{download-slice, verify-and-scan}` に対し未実装の `fetch --dest ... --sha-out ...` を記載し、`verify-and-scan` でも未対応フラグ `--cut-gz-out`・`--report-out`・`--delete-archive-after` を記載（実装は `--work-dir`・`--output`・`--cleanup-archive`）。
   - `independent_alibaba_audit.py`：実装の `--numbered-cut-gz` に対し `--numbered-batch-instance`・`--export-dir` を記載。
   - `scripts/alibaba_v2018.py`：実装の位置引数順 `directory extract ...` に対し `extract ... directory output` を記載し、`--window-specs` 出力内の `selection.json` を `replay prepare` ループから除外していなかった。
   - `independent_wheel_oracle.py`：実装の `core-cli --package ... --core-jsonl ...` および `http-replay --package ... --records ...` に対し `http-export --deployment-dir ...` を記載。
   - `probe_p2_http_and_perf.py` と `scripts/replay_oracle.py`：プローブが作成する `http_perf_run/{continuous_export,restored_export}` 中間ディレクトリが後続コマンドのパスから欠落し、`replay_oracle.py` の引数順も実装（`package records oracle route`、標準出力 JSON）と異なっていた。
   - 補助生証拠（`qa_d1_verify_alibaba_core.json`, `qa_d3_execution_routes.json`, `qa_e_control_r3_pairs.json`, `qa_i_*.json`）の生成コマンドが `README.md` に網羅されていなかった。

---

## 2. 修正設計（`audit/verdict_gate.py` および両 `summarize.py`）

### 2.1 3 値判定束と終了コード契約

共通ゲート評価基盤 [`audit/verdict_gate.py`](../../../audit/verdict_gate.py) を新設し、必須監査項目・ファイル間整合・所見重大度から総合判定と終了コードを一意に導出する。

| 総合判定 | 終了コード | 導出条件 | 承認範囲（`approved_routes` / `scope`） |
|---|---:|---|---|
| `GO` | `0` | 登録された全必須ゲートが厳格型検査の上で `PASS`、ファイル間整合が `PASS`、かつ `critical`／`major` 所見が `0` 件 | 実測検証された経路・環境のみ（非適格 Xeon ホストでは `["Standard"]` に限定） |
| `NO-GO` | `1` | いずれかの必須ゲートが `FAIL`（失敗件数 `> 0`、不一致 `> 0`、フォールバックの `Optimized` 偽装、ファイル間数値矛盾等）、または `critical`／`major` 所見が `1` 件以上 | `[]`（承認なし） |
| `INDETERMINATE` | `2` | `NO-GO` 条件に該当せず、必須生ファイルの欠損、JSON 破損、非オブジェクト JSON、厳格型違反（Python の `bool` と `int` の混同等）、または必須指定された項目（`--require-route Optimized` 等）が `UNEXECUTED` | `[]`（承認なし） |

### 2.2 未実施項目（`unexecuted_items`）と適用範囲外（`out_of_scope_items`）の分離

- **`unexecuted_items`（未実施項目）**：本来システム全体の経路・運用空間に属するが本監査実行では未実施であるため、**承認範囲を狭める項目**（例：非適格 CPU 上の実 `Optimized` 独立実行、物理電源断試験、4 日間 `1x` 実時間連続耐久、および旧 PR #21 `raw/` に記録ファイルが存在しない CLI 静的試験 JSON）。CLI フラグ（`--require-route Optimized`, `--require-static-tests`）で必須昇格させた場合は `INDETERMINATE`（終了コード `2`）となる。
- **`out_of_scope_items`（適用範囲外）**：当該フェーズ仕様の対象外である項目（例：実設備故障検出率・誤報率の主張、`m_384` の物理的健全性真値、Control-P3 対象の複数設備常時監視・有界履歴、非協調同一 UID プロセスによる直接ファイル改ざん防止）。

---

## 3. 既存の無変更生証拠に対する再判定と過去判定との比較

過去の生証拠ディレクトリおよび既存の `evidence.json` を一切変更せず、新集計器（`--compare-existing`）で再判定した結果は以下のとおりである。

| 監査対象 | 既存 `evidence.json` SHA-256（無変更） | 過去判定 | 新集計器の導出判定 | 終了コード | 必須ゲート合否 | 過去出力との差異・精査結果 |
|---|---|---|---|---:|---|---|
| Control-P1.1（PR #21） | `b8586f4ececea9b7ee52aee5e7fb081d9329b2dc7a518af16fb061616f0c032e` | `GO`（固定） | **`GO`（導出）** | `0` | **26 / 26 `PASS`**（失敗 0・判定不能 0） | 全 21 生プローブ＋固定 wheel 84 ファイル実測照合＋ファイル間整合（追跡システムコール数 `322`・ブラウザ版）はすべて合格。一方、旧 `summarize.py` がハードコードしていた CLI 静的試験 5 文字列は `raw/` に JSON がないため捏造せず `unexecuted_items` へ分離した（再実行時は `ext4-static-and-tests.json` 生成＋`--require-static-tests` で必須検証）。 |
| Control-P2（PR #23） | `e85dc95de9fab3e6f77a7401885a6a2720fe19b7b14accb425a8497327cce2b2` | `GO`（固定） | **`GO`（導出）** | `0` | **21 / 21 `PASS`**（失敗 0・判定不能 0・Minor 1） | 全 27 生 JSON（`qa_i_static_and_tests.json` を含む）＋開発者 EPYC `Optimized` 記録整合＋固定 wheel 84 ファイル照合＋ファイル間相互整合（番号付き原表 SHA-256・4 経路の状態件数・共同観測 34,089 行集計・R3 6 窓遷移）がすべて合格。UI Minor `CP2-MIN-01` も `qa_g_browser.json` の DOM 検査値から自動導出し、承認経路を `["Standard"]` に厳格限定した。 |

---

## 4. 監査器自身の自己検証（変異試験・否定試験・README CLI 照合）

[`audit/test_summarizer_contracts.py`](../../../audit/test_summarizer_contracts.py) により、以下 59 試験（内部ケース計 110 件超）を自動検証した。

1. **単一失敗注入の変異試験（Requirement 6）**：
   - Control-P1.1：Codex 指摘の `ext4-state-Standard.json` への失敗 1 件注入（サブプロセス CLI 実行を含む）をはじめ、`wheel_sha256` 不一致、開発者 `Optimized` 記録への `Standard` フォールバック混入、`D33-A02`/`A03` 基準再現崩れ・候補失敗、`Suite A`/`B`/`C`、`R01`〜`R03`、`rootmove`、PR #15〜#17、`cp1_fault`（`tmpfs` ステータス異常）、`cp1_conc`、`concurrent_publication`、数値オラクル不一致 1 件、Chromium エラー 1 件、停止画面 POST 1 件／差分 1 件、ファイル間 `traced_operations` 不整合の **全 26 必須ゲート個別変異** すべてで `NO-GO`・終了コード `1` を確認。
   - Control-P2：研究コード混入、親 `batch_instance` 不正行 1 件、通信ギャップ数不一致、`FIRST_CONTIGUOUS` 誤充足、C5 タグ不一致 1 件、Core CLI／フルフィールドオラクル不一致 1 件、**非適格ホストでの `Standard` フォールバックを `Optimized` 合格と偽装した変異**、R3 `core_mismatches=1`、配備拒否失敗、旧 `rev` 200 誤受理、Chromium 例外 1 件、全非回帰ハーネス失敗、および **直接 wheel と HTTP エクスポート間の状態件数矛盾（ファイル間不整合）** の **全 21 必須複合ゲート個別変異** すべてで `NO-GO`・終了コード `1` を確認。
2. **欠損・破損・型混同・必須未実施の否定試験（Requirement 7）**：
   - 生 JSON ファイルの個別欠損（Control-P1.1 全 21 ファイル＋Control-P2 全 27 ファイル＋開発者参照 JSON 2 件＝計 50 ケース）すべてで `INDETERMINATE`・終了コード `2` を確認。
   - 途中切断 JSON・非オブジェクト JSON（`[]`, `null`, `42`, `"str"`）計 10 ケースすべてで `INDETERMINATE`・終了コード `2` を確認。
   - Python 特有の厳格型混同（`bool` 欄への `1`、`int` 欄への `False` や `"130"`）すべてで `INDETERMINATE`・終了コード `2` を確認。
   - 全ゲート合格下での `Major` 所見 1 件注入で `NO-GO`・終了コード `1`、および `--require-route Optimized`・`--require-static-tests` 指定時の必須未実施で `INDETERMINATE`・終了コード `2` を確認。
3. **README 全再現コマンドの実装パーサ照合（Requirement 5）**：
   `audit/control-p1-1/README.md` および `audit/control-p2/README.md` の全 `bash` コードブロックを機械抽出し、各スクリプトの実 `ArgumentParser.parse_args()` および位置引数契約に対してドライラン照合を実施するとともに、`summarize.py` が要求する全生 JSON ファイル名が README の出力先として網羅されていることを検証した。
