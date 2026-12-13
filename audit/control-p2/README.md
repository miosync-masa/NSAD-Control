# Control-P2（PR #22 `d758fc5`）独立受入監査の再実行手順

監査対象はドラフト [PR #22](https://github.com/miosync-masa/NSAD-Control/pull/22) ブランチ `feat/control-p2-operational-replay` HEAD `d758fc52aa07e136dc3edb52fc7281e8ea87be77`、差分基準は Control-P1.1 承認後の `main` `360c90e392100b2cf5ddd21eaf13005c3aed9304` である。独立受入監査の総合報告は [`docs/qa/independent-control-p2/report.md`](../../docs/qa/independent-control-p2/report.md)、機械可読集計は [`docs/qa/independent-control-p2/evidence.json`](../../docs/qa/independent-control-p2/evidence.json)、各プローブの生出力は [`docs/qa/independent-control-p2/raw/`](../../docs/qa/independent-control-p2/raw/)、実 Chromium 画面証跡は [`docs/qa/independent-control-p2/screenshots/`](../../docs/qa/independent-control-p2/screenshots/) を参照する。

## 独立監査スイートの構成と独立性境界

| ファイル | 監査項目 | 製品コード `nsad_control` の import | 役割 |
|---|---|---|---|
| [`scan_parent_batch_instance.c`](scan_parent_batch_instance.c) / [`fetch_and_scan_parent.py`](fetch_and_scan_parent.py) | `QA-A1` | **なし（C99 独立スキャナ）** | Alibaba v2018 公式親原本 `batch_instance.tar.gz`（21.2 GB）の並列スライス取得（`download-slice`）、SHA-256 検証、全 `1,351,255,775` 行のストリーム走査（`verify-and-scan`）、`m_384` 全 `352,562` 行（1 始まりの元 CSV 行番号付き）抽出、Stage 0 原本抽出とのバイト一致検証 |
| [`independent_alibaba_audit.py`](independent_alibaba_audit.py) | `QA-A2..A3` / `QA-B1..B4` / `QA-C1..C3` / 直接 wheel `QA-D`・`QA-E` | **なし（固定 wheel 公開 API のみ）** | `machine_usage.tar.gz`・`batch_task.tar.gz`・番号付き `m_384` 抽出（`--numbered-cut-gz`）から `Raw-5D`／`Rate-5D`・34 連続参照区間・`FIRST_CONTIGUOUS`／`LONGEST_CONTIGUOUS`・因果 `C5` タグ（未来イベント削除・改変の非漏洩試験を含む）・P1b 反事実タグ置換 6 窓を独立再構成し、固定 wheel を直接駆動 |
| [`independent_wheel_oracle.py`](independent_wheel_oracle.py) | `QA-D1` / `QA-D2` / `QA-F3` | **なし（固定 wheel 公開 API のみ）** | Control の CLI 出力（`core-cli`）および HTTP エクスポート（`http-replay`：`records.jsonl`, `events.jsonl`, `control_log.json`, `session.json`, `meta.json`）を、固定 wheel の `CausalRateTransformer`・`NSADStreamingEngine`・`ContextConditionedNSADEngine` 直接実行結果と全 `248,832` 複合項目で突合。連続完走と中央 `17,166` 行別プロセス復元の全 `34,334` 記録一致も検証 |
| [`probe_p2_http_and_perf.py`](probe_p2_http_and_perf.py) | `QA-F3` / `QA-H` | **なし（別 OS プロセス HTTP / WebSocket）** | 実 `ext4` 上でバックエンドを独立 OS プロセスとして起動し、`1x` 再生・一時停止、前方／後方シーク、旧リビジョン 6 操作＋跨ぎ復元の HTTP 409 拒否、中央 `17,166` 行保存、参照欠損時の復元拒否（HTTP 400）、別プロセス（新 `boot_id`）からの全行再演算照合付き復元と完走、処理遅延・MAX 速度・RSS 推移・WebSocket 再同期量を測定 |
| [`probe_p2_adversarial.py`](probe_p2_adversarial.py) | `QA-F1` / `QA-F2` / `QA-F4` | `nsad_control.replay` / HTTP `TestClient` | 配備同一性の拒否系 10 ケース（`unpickle` 前の SHA-256／`READY` 検証による信頼不能 `.ref` pickle 爆弾遮断を含む）と、実 `ext4` および Linux mount namespace 上の実カーネル `tmpfs` `ENOSPC`（`unshare -Ur -m`）を含む配備作成トランザクション障害 9 ケースを検証 |
| [`probe_p2_auxiliary.py`](probe_p2_auxiliary.py) | `QA-D3` / `QA-E` / `QA-I` | `scripts/compare_tag_pair.py`（サブプロセス経由；`routes` は固定 wheel 公開 API のみ） | 固定 wheel の公開 API（`fit_frozen_reference` → `core_ref.create_engine(...)`、`fit_context_reference` → `ContextConditionedNSADEngine(p2_ref, ...)`）と 2 コンテキスト合成 fixture を用いた実エンジンの `execution_info` 取得・動作検証・CPU／実行環境適格性の独立診断（`routes`；独立監査完了へは非昇格）、R3 反事実タグ置換 6 対の配備検証（`r3-pairs`）、および固定 wheel・凍結差分・`pytest`・`vitest`・本番ビルド・`pip check`・`ruff` の生 JSON 記録（`static-checks`） |
| [`probe_p2_browser.cjs`](probe_p2_browser.cjs) | `QA-G` / ブラウザ `QA-H` | **なし（実 Chromium + CDP WebSocket）** | Headless Chromium で `replay-m_384-longest` 全 `34,334` 行を MAX 完走し、5 特徴量と Gate 1 六観測器の分離、Phase 2 `HOLD` の `INSPECT` 表示、三つの時計モーダル、UI シーク・保存・模擬途絶・バックエンド再起動後の WS 自動再接続・UI 復元、反事実タグバッジ、`1920`／`1280` 幅レイアウト、JS ヒープ・DOM ノード数を検証 |
| [`summarize.py`](summarize.py) | 必須ゲート評価・総合判定導出 | **なし** | 27 件の生 JSON 証拠の再帰的厳格型・キー集合・配列要素・ケース別必須 `Standard` 経路証拠・相互整合を検証し、`Standard` 経路のみを承認対象として総合判定（`GO`=終了コード `0` / `NO-GO`=終了コード `1` / `INDETERMINATE`=終了コード `2`）と承認範囲を導出 |

---

## 1. 環境準備（実 `ext4` 作業領域）

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
npm --prefix frontend run build
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NSAD_GATE1_PATH=Standard
PY=.venv/bin/python
WORK=$(mktemp -d /var/lib/disk-mounts/audit-p2-XXXXXX)
RAW="$WORK/raw"
SHOTS="$WORK/screenshots"
ALIBABA_DIR=/path/to/NSAD/ALIBABA/v2018
NSAD_REPO=/path/to/NSAD
mkdir -p "$WORK/catalog" "$WORK/cuts" "$WORK/tmp" "$RAW" "$SHOTS"
export TMPDIR="$WORK/tmp"
```

> 既存の提出済証拠（`docs/qa/independent-control-p2/`）を上書きしないよう、新規ディレクトリ `$RAW`／`$SHOTS` に出力する。

---

## 2. `QA-A`〜`QA-E`：Alibaba v2018 親原本走査と独立再構成

`$ALIBABA_DIR` に公式配布の `machine_usage.tar.gz`・`batch_task.tar.gz`・`machine_meta.tar.gz`・`container_meta.tar.gz` を配置する。親 `batch_instance.tar.gz`（21,204,654,955 B）を再取得して全 `1,351,255,775` 行から検証する場合は以下を実行する。

```bash
# QA-A1: 親 batch_instance.tar.gz の並列スライス取得・SHA-256 検証・全 13.5 億行スキャン
for k in 0 1 2 3; do
  $PY audit/control-p2/fetch_and_scan_parent.py download-slice \
    --archive "$WORK/batch_instance.tar.gz" --slice "$k/4" --workers 24
done
$PY audit/control-p2/fetch_and_scan_parent.py verify-and-scan \
  --archive "$WORK/batch_instance.tar.gz" \
  --work-dir "$WORK/parent_scan" \
  --machine m_384 \
  --stage0-cohort "$ALIBABA_DIR/cohort_batch_instance.csv" \
  --output "$RAW/qa_a1_parent_batch_instance.json" \
  --cleanup-archive

# QA-A2..A3, QA-B1..B4, QA-C1..C3, 直接 wheel QA-D / QA-E
$PY audit/control-p2/independent_alibaba_audit.py \
  --alibaba-dir "$ALIBABA_DIR" \
  --numbered-cut-gz "$WORK/parent_scan/m_384_batch_instance.csv.gz" \
  --nsad-repo "$NSAD_REPO" \
  --machine m_384 \
  --output "$RAW/qa_abcde_independent_alibaba.json"
```

---

## 3. 実 `ext4` カタログ配備と `QA-D`・`QA-E`・`QA-F`・`QA-G`・`QA-H`

```bash
# Control 変換器での配備生成（directory 引数は extract サブコマンドの前に置く）
$PY scripts/alibaba_v2018.py "$ALIBABA_DIR" verify machine_usage batch_task machine_meta container_meta
$PY scripts/alibaba_v2018.py "$ALIBABA_DIR" extract \
  m_384 "$WORK/cuts/m_384_core.csv" > "$WORK/cuts/m_384_core.json"
$PY scripts/alibaba_v2018.py "$ALIBABA_DIR" extract \
  --c5 --instance-cut "$WORK/parent_scan/m_384_batch_instance.csv.gz" \
  --window-specs "$WORK/cuts/windows" \
  m_384 "$WORK/cuts/m_384_c5.csv" > "$WORK/cuts/m_384_c5.json"

PYTHONPATH=backend $PY -m nsad_control.replay prepare \
  "$WORK/cuts/m_384_core.json" "$WORK/cuts/m_384_core.csv" "$WORK/catalog"
PYTHONPATH=backend $PY -m nsad_control.replay prepare \
  "$WORK/cuts/m_384_c5.json" "$WORK/cuts/m_384_c5.csv" "$WORK/catalog"
for spec in "$WORK/cuts/windows/"replay-*.json; do
  PYTHONPATH=backend $PY -m nsad_control.replay prepare \
    "$spec" "$WORK/cuts/m_384_c5.csv" "$WORK/catalog"
done

# QA-D1: Core CLI オラクル＋番号付き原表からの独立照合
NSAD_CONTROL_REPLAY_CATALOG="$WORK/catalog" PYTHONPATH=backend \
  $PY -m nsad_control.replay core replay-m_384-core-longest > "$WORK/core_cli.jsonl"
$PY audit/control-p2/independent_wheel_oracle.py core-cli \
  --package "$WORK/catalog/replay-m_384-core-longest" \
  --core-jsonl "$WORK/core_cli.jsonl" \
  --output "$RAW/qa_d1_core_cli_oracle.json"
tar -xzOf "$ALIBABA_DIR/machine_usage.tar.gz" | \
  LC_ALL=C awk -F, '$1=="m_384" {print NR "," $0; n++} END {if (!n) exit 1}' \
  > "$WORK/cuts/independent_m_384_raw.csv"
$PY scripts/verify_alibaba_core.py \
  "$WORK/cuts/independent_m_384_raw.csv" \
  "$WORK/catalog/replay-m_384-core-longest" \
  "$WORK/core_cli.jsonl" \
  Standard --policy LONGEST_CONTIGUOUS > "$RAW/qa_d1_verify_alibaba_core.json"

# QA-D3 & QA-E: 実行経路・フォールバック非計上検査＋R3 反事実 6 対の配備比較
$PY audit/control-p2/probe_p2_auxiliary.py routes \
  --dev-c5-json docs/qa/control-p2/alibaba_c5_replay.json \
  --output "$RAW/qa_d3_execution_routes.json"
$PY audit/control-p2/probe_p2_auxiliary.py r3-pairs \
  --catalog "$WORK/catalog" \
  --base-id replay-m_384-longest \
  --route Standard \
  --output "$RAW/qa_e_control_r3_pairs.json"

# QA-F3 & QA-H: HTTP/WebSocket 実再生・中央 17,166 行保存・別プロセス復元・性能測定
# エクスポート出力先は $WORK/http_perf/http_perf_run/{continuous_export,restored_export}
$PY audit/control-p2/probe_p2_http_and_perf.py \
  --catalog "$WORK/catalog" --work-dir "$WORK/http_perf" --phase process1 \
  --output "$RAW/qa_f3_h_http_and_perf.json"
$PY audit/control-p2/probe_p2_http_and_perf.py \
  --catalog "$WORK/catalog" --work-dir "$WORK/http_perf" --phase process2 \
  --output "$RAW/qa_f3_h_http_and_perf.json"

# QA-D2 & QA-F3: PR #2 固定投影（314,603 比較）＋独立フルフィールドオラクル（248,832 比較＋復元前後 34,334 行比較）
git show d271efc0d139476f11804276313680c859fc0e6b:audit/mvp/oracle.py > "$WORK/oracle.py"
$PY scripts/replay_oracle.py \
  "$WORK/catalog/replay-m_384-longest" \
  "$WORK/http_perf/http_perf_run/continuous_export/records.jsonl" \
  "$WORK/oracle.py" \
  Standard > "$RAW/qa_d2_pr2_fixed_projection.json"
$PY audit/control-p2/independent_wheel_oracle.py http-replay \
  --package "$WORK/catalog/replay-m_384-longest" \
  --records "$WORK/http_perf/http_perf_run/continuous_export/records.jsonl" \
  --events-jsonl "$WORK/http_perf/http_perf_run/continuous_export/events.jsonl" \
  --control-log-json "$WORK/http_perf/http_perf_run/continuous_export/control_log.json" \
  --session-json "$WORK/http_perf/http_perf_run/continuous_export/session.json" \
  --meta-json "$WORK/http_perf/http_perf_run/continuous_export/meta.json" \
  --pr2-oracle "$WORK/oracle.py" \
  --compare-restored "$WORK/http_perf/http_perf_run/restored_export/records.jsonl" \
  --route Standard \
  --output "$RAW/qa_d2_f3_http_wheel_oracle.json"

# QA-F1, QA-F2, QA-F4: 同一性拒否 10 ケース＋実 ext4 / tmpfs ENOSPC 配備トランザクション 9 ケース
PYTHONPATH=backend $PY audit/control-p2/probe_p2_adversarial.py \
  --work-dir "$WORK/adv" --output "$RAW/qa_f1_f2_f4_adversarial.json"

# QA-G & Browser QA-H: 実 Chromium 34,334 行再生・UI・WebSocket 再接続監査（qa_g_browser.json を出力）
PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
NSAD_CONTROL_STORAGE="$WORK/browser_storage" NSAD_CONTROL_REPLAY_CATALOG="$WORK/catalog" \
  PYTHONPATH=backend $PY -m nsad_control --host 127.0.0.1 --port "$PORT" &
SRV_PID=$!
QA_CHROMIUM=/path/to/chrome QA_PUPPETEER=/path/to/puppeteer-core QA_NO_SANDBOX=1 \
  node audit/control-p2/probe_p2_browser.cjs "http://127.0.0.1:$PORT" \
  replay-m_384-longest replay-m_384-longest-r3-high-0-counterfactual "$RAW" "$SHOTS"
kill "$SRV_PID" 2>/dev/null || true
```

---

## 4. `QA-I` 非回帰スイート（全 15 件の生 JSON 出力）と総合判定の導出

```bash
# 静的境界・固定 wheel・pytest・vitest・本番ビルド・pip check・ruff
$PY audit/control-p2/probe_p2_auxiliary.py static-checks \
  --base-ref 360c90e392100b2cf5ddd21eaf13005c3aed9304 \
  --output "$RAW/qa_i_static_and_tests.json"

# 状態機械 130 遷移（実データカタログ有効下）、Control-P1 障害注入 15/15、排他 7/7、Control-P1.1 50/50
NSAD_CONTROL_REPLAY_CATALOG="$WORK/catalog" PYTHONPATH=backend \
  $PY scripts/qa2_state_machine_scan.py "$RAW/qa_i_state_machine.json"
PYTHONPATH=backend $PY scripts/cp1_fault_injection_harness.py "$RAW/qa_i_cp1_fault.json"
PYTHONPATH=backend $PY scripts/cp1_concurrency_harness.py "$RAW/qa_i_concurrency.json"
$PY scripts/control_p11_probe.py "$WORK/p11_probe" "$RAW/qa_i_control_p11.json"

# D-33 R01〜R03・D33-A01〜A03（I-1〜I-17）
$PY audit/control-p1-d33/probe_r01.py "$WORK/d33-r01" "$RAW/qa_i_d33_r01.json"
$PY audit/control-p1-d33/probe_r02.py "$WORK/d33-r02" "$RAW/qa_i_d33_r02.json"
$PY audit/control-p1-d33/probe_r03.py "$WORK/d33-r03" "$RAW/qa_i_d33_r03.json"
$PY audit/control-p1-d33/probe_rootmove.py "$WORK/d33-rootmove" "$RAW/qa_i_d33_rootmove.json"
$PY audit/control-p1-d33/probe_view.py "$WORK/d33-view" "$RAW/qa_i_d33_view.json"
$PY audit/control-p1-d33/crash_model_audit.py . "$WORK/d33-crash" "$RAW/qa_i_d33_crashmodel.json"

# PR #15〜#17 固定耐久性プローブ 9/9
git show 92b8b07c015a348f7e9748563d44bda3ed563c11:audit/control-p1-independent/durability.py > "$WORK/pr15_durability.py"
git show 86d4596c4ffd7c06719964332f4a2da2cca2f216:audit/control-p1-reaccept/commit_boundaries.py > "$WORK/pr16_commit_boundaries.py"
git show 8cf4029fc45347b77aaf62ee038833394d6e9cb5:audit/control-p1-ledger-reaccept/durability_edges.py > "$WORK/pr17_durability_edges.py"
PYTHONPATH=backend $PY "$WORK/pr15_durability.py" Standard "$RAW/qa_i_pr15.json"
PYTHONPATH=backend $PY "$WORK/pr16_commit_boundaries.py" Standard "$RAW/qa_i_pr16.json"
PYTHONPATH=backend $PY "$WORK/pr17_durability_edges.py" Standard "$RAW/qa_i_pr17.json"

# 合成 7 シナリオ数値オラクル（92,445 比較）と実 Chromium 7 シナリオ
git worktree add --detach "$WORK/wt-pr2" d271efc0d139476f11804276313680c859fc0e6b
git show e22db740e05552984e2a27495a408e388122c0ae:audit/reaudit/matrix.py > "$WORK/matrix.py"
git show e22db740e05552984e2a27495a408e388122c0ae:audit/reaudit/browser.cjs > "$WORK/syn_browser.cjs"
BASE_PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
CAND_PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
NSAD_CONTROL_STORAGE="$WORK/syn_base_var" PYTHONPATH="$WORK/wt-pr2/backend" \
  $PY -m nsad_control --host 127.0.0.1 --port "$BASE_PORT" &
BASE_PID=$!
NSAD_CONTROL_STORAGE="$WORK/syn_cand_var" PYTHONPATH=backend \
  $PY -m nsad_control --host 127.0.0.1 --port "$CAND_PORT" &
CAND_PID=$!
$PY "$WORK/matrix.py" "$WORK/wt-pr2/audit/mvp/oracle.py" \
  "http://127.0.0.1:$BASE_PORT" "http://127.0.0.1:$CAND_PORT" \
  Standard "$RAW/qa_i_synthetic_matrix.json"
mkdir -p "$WORK/syn_browser_out"
QA_CHROMIUM=/path/to/chrome QA_PUPPETEER=/path/to/puppeteer-core QA_NO_SANDBOX=1 \
  node "$WORK/syn_browser.cjs" "http://127.0.0.1:$CAND_PORT" \
  "$RAW/qa_i_synthetic_matrix.json" "$WORK/syn_browser_out"
cp "$WORK/syn_browser_out/browser.json" "$RAW/qa_i_synthetic_browser.json"
kill "$BASE_PID" "$CAND_PID" 2>/dev/null || true
git worktree remove --force "$WORK/wt-pr2"

# 全 27 件の生証拠から総合判定を導出（GO=0, NO-GO=1, INDETERMINATE=2）
$PY audit/control-p2/summarize.py \
  --compare-existing docs/qa/independent-control-p2/evidence.json \
  "$RAW" "$WORK/reproduced_evidence.json"
rm -rf "$WORK"
```

## 5. 監査集計器自体の自己検証（変異試験・否定試験・CLI 契約照合）

```bash
.venv/bin/python -m pytest -o addopts='' -q audit/test_summarizer_contracts.py
```

実 `Optimized` 経路は適格 CPU（AMD EPYC 9V74 等）でのみ実行可能であるが、現行の [`summarize.py`](summarize.py) は **`Standard` 経路のみを承認対象** とする（`GO` 時の `approved_routes` は常に `["Standard"]`）。ファイル名・ディレクトリ名・バイトハッシュ・正規化 JSON ハッシュだけでは独立実行主体の来歴を証明できないため、`--optimized-raw-dir` による `Optimized` 承認機能は実装対象外であり、`--optimized-raw-dir` または `--require-route Optimized` を指定した場合は明示的に `INDETERMINATE`（終了コード `2`）を返す。`routes` プローブで取得した CPU／実行環境適格性、Core／Phase 2 の実 `execution_info`、および開発者提出の `Optimized` 記録整合性は診断情報としてのみ保持し、独立監査完了へ昇格させない（将来の `Optimized` 独立監査は来歴束縛設計を伴う別タスクとして分離）。また `Standard` 経路の必須ケースごとに経路証拠（`execution_paths` 等）を検証し、欠損は `INDETERMINATE`（終了 `2`）、矛盾・意図しないフォールバックは `NO-GO`（終了 `1`）とし、過去の証拠に存在しない項目の合格値補完や明示的 `false` の `true` 上書きは一切行わない。
