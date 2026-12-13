# 独立監査基盤の判定導出・CLI 契約整合・自己検証（PR #21／PR #23／PR #25 指摘対応）

| 項目 | 内容 |
|---|---|
| 対象リポジトリ | `miosync-masa/NSAD-Control` |
| 分岐基準 `main` | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 統合確認済最新 `main` / 正式タグ | `7ce2dfb58adc5981b53619c812fe867c3b006e3d`（正式タグ `control-p3.1-stage2`、競合 0・Stage 2 監査証拠 86/86 SHA-256 完全一致） |
| 対象監査スイート | `audit/control-p1-1/`（PR #21）・`audit/control-p2/`（PR #23）・共通評価基盤 `audit/verdict_gate.py` |
| 保護対象の変更有無 | 過去の監査証拠（`docs/qa/independent-control-p1-1/`, `docs/qa/independent-control-p2/`）・Stage 2 監査証拠／正式タグ・開発者証拠・固定 wheel・製品コード・既存試験とも **差分 0** |
| 機械可読検証結果 | [`docs/qa/audit-tooling-hardening/evidence.json`](evidence.json) |
| 監査器自己検証スイート | [`audit/test_summarizer_contracts.py`](../../../audit/test_summarizer_contracts.py)（**102 試験・全件合格**＝既存 59 試験＋新規 P1/P2 43 試験） |

---

## 1. 背景と問題の本質

過去の独立監査 PR #21（Control-P1.1）および PR #23（Control-P2）に同梱された集計器・再現手順には以下の構造的欠陥が存在し、さらに PR #25 初回提出（`62af1c1`）に対する Codex レビューで P1・P2 の 2 件が確認された。

1. **判定と終了コードのハードコード（PR #21／PR #23）**：
   `audit/control-p1-1/summarize.py` および `audit/control-p2/summarize.py` が生 JSON 証拠の集計値を転記するのみで、必須項目の合否評価を行わず `"overall": "GO"` と終了コード `0` を無条件に返していた。
2. **生 JSON 裏付けのない文字列の混入（Control-P1.1）**：
   旧 `audit/control-p1-1/summarize.py` は、`raw/` に静的試験 JSON が存在しない状態で `backend_pytest: "146 passed ..."` 等の固定文字列を出力していた。
3. **README 再現コマンドと実装 CLI パーサの乖離（Control-P2）**：
   `fetch_and_scan_parent.py`、`independent_alibaba_audit.py`、`scripts/alibaba_v2018.py`、`independent_wheel_oracle.py`、`probe_p2_http_and_perf.py`（`http_perf_run/` 中間ディレクトリ）、`scripts/replay_oracle.py`、および補助生証拠生成コマンド（`probe_p2_auxiliary.py`）に引数順・フラグ名・記載漏れの乖離があった。
4. **P1（PR #25 `62af1c1` 指摘）：適格 CPU 上の `execution_info` 確認による `Optimized` 誤承認**：
   `62af1c1` の `probe_p2_auxiliary.py routes` と `audit/control-p2/summarize.py` は、2 つのエンジンを生成して `execution_info` を読むだけの適格性プローブ結果を独立 `Optimized` 監査完了と同一視し、適格 CPU 上では必須監査試験が `Standard` のみでも `approved_routes` に `"Optimized"` を追加し、`--require-route Optimized` を `GO`（終了コード `0`）としていた。
5. **P2（PR #25 `62af1c1` 指摘）：辞書・リスト内部での Python 強制型変換等価比較のすり抜け**：
   `62af1c1` の `audit/verdict_gate.py:assert_equal` はトップレベルの `bool` のみを特別扱いし、辞書・リストの比較を Python 標準の `actual != expected` に委ねていたため、`checkpoint_midpoint_17166.restored_from.identity_match` を `{"core": 1, "phase2": 1}` に改変しても `{"core": true, "phase2": true}` と等価判定されて `GO`（終了コード `0`）となっていた。

---

## 2. 修正設計（`audit/verdict_gate.py`・`probe_p2_auxiliary.py`・両 `summarize.py`）

### 2.1 3 値判定束と終了コード契約

共通ゲート評価基盤 [`audit/verdict_gate.py`](../../../audit/verdict_gate.py) により、必須監査項目・ファイル間整合・所見重大度から総合判定と終了コードを一意に導出する。

| 総合判定 | 終了コード | 導出条件 | 承認範囲（`approved_routes` / `scope`） |
|---|---:|---|---|
| `GO` | `0` | 登録された全必須ゲートが再帰的厳格型検査の上で `PASS`、ファイル間整合が `PASS`、かつ `critical`／`major` 所見が `0` 件 | 独立した必須監査試験スイート全体が完了・合格した経路・環境のみ |
| `NO-GO` | `1` | いずれかの必須ゲートが `FAIL`（失敗件数 `> 0`、不一致 `> 0`、フォールバックの `Optimized` 偽装、開発者記録の独立証拠流用、ファイル間数値矛盾等）、または `critical`／`major` 所見が `1` 件以上 | `[]`（承認なし） |
| `INDETERMINATE` | `2` | `NO-GO` 条件に該当せず、必須生ファイルの欠損、JSON 破損、非有限 JSON 定数（`NaN`/`Infinity`）、欠損キー・余分なキー、再帰的厳格型違反（`bool` と `int`・`int` と `float`・配列要素不正等）、または必須指定項目（`--require-route Optimized` 等）が `UNEXECUTED` | `[]`（承認なし） |

### 2.2 P1：`Optimized` 承認範囲の 4 層分離

[`audit/control-p2/probe_p2_auxiliary.py`](../../../audit/control-p2/probe_p2_auxiliary.py)、[`audit/control-p2/summarize.py`](../../../audit/control-p2/summarize.py)、および [`audit/control-p1-1/summarize.py`](../../../audit/control-p1-1/summarize.py) において、以下の 4 概念を厳密に分離した。

1. **CPU 適格性（`host_cpu_eligible`）**：監査ホスト環境が実 `Optimized` 実行に適格であるか。
2. **実行経路の選択（`route_selection_verified_without_fallback` / `selected_execution_paths`）**：`NSAD_GATE1_PATH=Optimized` 指定時に Core・Phase 2 双方がフォールバックせず `"Optimized"` を選択したか（`probe_p2_auxiliary.py routes` は適格ホストでも `independent_optimized_audit_completed: false`・`ELIGIBLE_ROUTE_SELECTED_ONLY_AUDIT_NOT_EXECUTED` を記録する）。
3. **開発者提出記録の整合確認（`developer_epyc_9v74_record_consistency_verified`）**：開発者側の AMD EPYC 9V74 実測記録の内部整合・経路間ダイジェスト一致（独立監査完了には一切算入しない）。
4. **独立必須監査スイートの完了（`independent_audit_completed`）**：`Standard` 生証拠や開発者提出ディレクトリ／SHA-256 と別名でない独立 `--optimized-raw-dir` が提出され、経路依存の全必須監査ゲートが実 `"Optimized"` 経路で完走・合格した場合にのみ `true` となり、そのときに限り `"Optimized"` を `approved_routes` へ追加する。未提出時に `--require-route Optimized` を指定した場合は適格 CPU 上であっても `INDETERMINATE`（終了コード `2`）を返す。

### 2.3 P2：再帰的な厳格型・キー集合・配列要素検査

[`audit/verdict_gate.py`](../../../audit/verdict_gate.py) および両 `summarize.py` で以下を徹底した。

- **2 パス再帰厳格比較（`assert_equal` / `validate_strict_container_types`）**：値比較の前に `type(actual) is type(expected)` を辞書値・リスト要素へ再帰適用し、`bool` と `int`（`True` 対 `1`、`False` 対 `0`）および `int` と `float`（`1` 対 `1.0`、`2275` 対 `2275.0`）の混同をすべて `EvidenceSchemaError`（`INDETERMINATE`・終了コード `2`）として拒否する。強制型変換を伴う旧 `require_number` は廃止し厳格な `require_float` に統一した。
- **欠損キー・余分なキーの拒否（`require_dict(..., required_keys=..., optional_keys=...)` / `require_typed_map`）**：全 21 件（P1.1）＋全 27 件（P2）の生 JSON・開発者参照 JSON・`deploy/nsad_pin.json`・`--findings-json` において、必須キー欠損および未知の余分なキー混入を再帰的に検出・拒否する。
- **配列要素および非有限定数の再帰検査（`require_typed_list` / `load_strict_json_object`）**：`catalog_after_new_save`、`accepted_after`、`verified_widths`、`stage2`、`failures`、`errors`、`--findings-json` 等の全配列要素の型・構造を要素単位で検査し（長さが異なる配列でも要素型違反を先に検出）、JSON 中の `NaN`／`Infinity`／`-Infinity` も読込時に即座に拒否する。

---

## 3. 既存の無変更生証拠に対する動的再判定と過去判定との比較

過去の生証拠ディレクトリおよび既存の `evidence.json` を一切変更せず、新集計器（`--compare-existing`）で再判定した結果は以下のとおりである。

| 監査対象 | 既存 `evidence.json` SHA-256（無変更） | 過去判定 | 新集計器の導出判定 | 終了コード | 必須ゲート合否 | 承認経路・精査結果 |
|---|---|---|---|---:|---|---|
| Control-P1.1（PR #21） | `b8586f4ececea9b7ee52aee5e7fb081d9329b2dc7a518af16fb061616f0c032e` | `GO`（固定） | **`GO`（導出）** | `0` | **26 / 26 `PASS`**（失敗 0・判定不能 0） | `approved_routes: ["Standard"]`。全 21 生 JSON＋開発者 EPYC 記録 2 件＋固定 wheel 84 ファイル実測照合が再帰的厳格型検査を通過。`raw/` に不在の CLI 静的試験 JSON は捏造せず `unexecuted_items` に分離。 |
| Control-P2（PR #23） | `e85dc95de9fab3e6f77a7401885a6a2720fe19b7b14accb425a8497327cce2b2` | `GO`（固定） | **`GO`（導出）** | `0` | **21 / 21 `PASS`**（失敗 0・判定不能 0・Minor 1） | `approved_routes: ["Standard"]`。全 27 生 JSON＋開発者 EPYC 記録＋固定 wheel 84 ファイル照合＋ファイル間相互整合が再帰的厳格型検査を通過し、UI Minor `CP2-MIN-01` を自動導出。 |

---

## 4. 監査器自己検証（102 試験）と最新 `main`（Stage 2 正式閉鎖後）統合確認

1. **自己検証スイート [`audit/test_summarizer_contracts.py`](../../../audit/test_summarizer_contracts.py) — 全 `102 passed`**：
   - **既存 59 試験の完全維持**：P1.1 全 26 ゲート・P2 全 21 ゲートの単一失敗注入変異試験（全件 `NO-GO`・終了コード `1`）、全 50 ファイル個別欠損試験、破損・非オブジェクト JSON 10 ケース、トップレベル型混同、Major 所見注入、必須未実施、および両 `README.md` 全コマンドの `argparse` ドライラン照合。
   - **新規 P1 試験**：Codex P1 反例（適格 CPU＋`execution_info.path=="Optimized"`＋偽装完了フラグでも `approved_routes==["Standard"]`・`--require-route Optimized` で `INDETERMINATE` 終了コード `2`）、`probe_p2_auxiliary.py routes` の未完了明示、適格性と選択経路の矛盾（`NO-GO` 終了コード `1`）、`--optimized-raw-dir` に対する `Standard`／開発者ディレクトリ別名・開発者ファイル SHA 流用・一部ファイル欠損・`Standard` フォールバック混入の拒否と、全必須スイート独立完了時のみの `["Standard", "Optimized"]` 承認。
   - **新規 P2 試験**：Codex P2 反例（`identity_match={"core": 1, "phase2": 1}` → `INDETERMINATE` 終了コード `2`、対照 `{"core": True, "phase2": False}` → `NO-GO` 終了コード `1`）、ネストされた `bool`/`int` 混同 7 ケース、`int`/`float` 混同 10 ケース、深いネストの不正型＋`NaN` 定数 6 ケース、ルート／ネスト辞書および `nsad_pin.json`・`--findings-json` の欠損キー・余分キー 14 ケース、不正配列要素 8 ケース。
2. **最新 `main`（`7ce2dfb` / 正式タグ `control-p3.1-stage2`）との統合可能性確認**：
   - PR #25 の変更対象 9 ファイルは Stage 2 で追加された 88 ファイル（`audit/control-p3-1-stage2*/`, `docs/qa/*control-p3-1*`）および製品コードと重複パス **0 件**であり、3-way マージ競合 **0 件**を確認。
   - 最新 `main` との統合ツリー上で `sha256sum --check docs/qa/control-p3-1/stage2-audit.sha256`（86/86 OK）、Stage 2 監査自己検証全 251 試験、PR #25 自己検証全 102 試験、バックエンド全 298 試験、フロントエンド全 7 試験、`ruff` の全件通過を確認した。
