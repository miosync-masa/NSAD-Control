# Control-P1.1（PR #20 `de811a4`）独立差分監査の再実行手順

監査対象はドラフト PR #20 `de811a4192c8b9db0f8009186dd2221f33f10d3f`（製品コミット `e4e64bb4752ee5a524336312ff00f2ede8c18c32`）、差分基準は `main` `6bd3a3f52739d72f617eeafafa5f40465130935c` である。監査結果は [`docs/qa/independent-control-p1-1/report.md`](../../docs/qa/independent-control-p1-1/report.md) および [`docs/qa/independent-control-p1-1/evidence.json`](../../docs/qa/independent-control-p1-1/evidence.json) を参照する。

本ディレクトリの [`probe_p11_independent.py`](probe_p11_independent.py) は製品コードを一切 `import` せず、すべてのバックエンドを [`audit/control-p1-d33/faultsrv.py`](../control-p1-d33/faultsrv.py) 経由の独立 OS プロセスとして起動する。これにより、ディレクトリ inode 上の `flock` 排他、`SIGKILL`、システムコール境界での `EIO`／`ENOSPC` 注入、および旧版（`6bd3a3f`）と候補（`de811a4`）の版間引き継ぎを実プロセス・実 `ext4` 上で検証する。

## 1. 環境準備

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
npm --prefix frontend run build
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NSAD_GATE1_PATH=Standard
PY=.venv/bin/python
EXT4_WORK=$(mktemp -d /var/lib/disk-mounts/audit-p1-1-XXXXXX)
RAW="$EXT4_WORK/raw"
mkdir -p "$RAW" "$EXT4_WORK/tmp"
export TMPDIR="$EXT4_WORK/tmp"
git worktree add --detach "$EXT4_WORK/wt-main" 6bd3a3f52739d72f617eeafafa5f40465130935c
```

## 2. Control-P1.1 独立敵対的プローブ（実 `ext4`）

```bash
$PY audit/control-p1-1/probe_p11_independent.py \
  "$EXT4_WORK/wt-main" \
  "$EXT4_WORK/indep" \
  "$RAW/ext4-independent-p11-Standard.json"
```

検証スイートの構成は以下のとおり。

| スイート | 対象 | 主な検証内容 |
|---|---|---|
| `Suite A`（`A1`〜`A10`） | `D33-A02`／`I-16` | 稼働中の `state/checkpoint-list.json` 削除・7種の破損（0バイト、不正JSON、旧部分集合、幽霊ID、重複ID、パストラバーサル、壊れた symlink）に対する `restore` 先行／`save` 先行双方の無再起動回復、台本保存横断シーク時の回復、非保存シーク・ディレクトリ置換時の観察確認、台帳欠損・破損時の 503 拒否、`repair_checkpoint_view` 中および台帳同期後ビュー置換前の `EIO`／`ENOSPC`／`SIGKILL`＋`STORAGE_LOCKED` 競合者の未確定非表示と差分ゼロ、コールド起動時の破損台帳停止・未封印偽造保存の不採用・鍵欠損停止 |
| `Suite B`（`B1`〜`B5`） | `D33-A03`／`I-17` | 初回発番3段階（準備標識・暫定 `revision.json`・完了標識）の6境界×（`EIO`／`ENOSPC`／`SIGKILL`）全18ケース、暫定記録 `last_rev=5` の単調下限維持、旧形式5像＋半書き準備標識＋symlink標識の全7像フェイルクローズ（`MISSING`・409・差分ゼロ）、完了後の `revision.json` 削除（保存0件）での `MISSING` 停止、準備標識と5種の既存履歴矛盾での `CORRUPTED` 停止（差分ゼロ） |
| `Suite C` | 版間互換性 | `6bd3a3f` プロセスが実 `ext4` 上で作成した手動保存・台本保存・自動保存・封印鍵を、別プロセスの `de811a4` でそのまま起動・一覧表示・双方復元（`rev 1`, `rev 2`）・旧 `rev 0` 操作 409 拒否・WebSocket 先頭再同期・既存保存と封印鍵のバイト無変更・新規保存追記（計3件）まで検証 |

## 3. D-33 無変更プローブによる修正前後比較と電源断モデル（実 `ext4`）

```bash
# D33-A02 修正前後（無変更の probe_view.py）
PYTHONPATH="$EXT4_WORK/wt-main/backend" $PY audit/control-p1-d33/probe_view.py \
  "$EXT4_WORK/view-before" "$RAW/ext4-view-before-6bd3a3f.json"
$PY audit/control-p1-d33/probe_view.py \
  "$EXT4_WORK/view-after" "$RAW/ext4-view-after-de811a4.json"

# D33-A03 修正前後（無変更の crash_model_audit.py）
$PY audit/control-p1-d33/crash_model_audit.py \
  "$EXT4_WORK/wt-main" "$EXT4_WORK/crash-before" "$RAW/ext4-crashmodel-before-6bd3a3f-Standard.json"
$PY audit/control-p1-d33/crash_model_audit.py \
  . "$EXT4_WORK/crash-after" "$RAW/ext4-crashmodel-after-de811a4-Standard.json"

# 開発者プローブの無変更再実行（実 ext4）
$PY scripts/control_p11_probe.py \
  "$EXT4_WORK/dev-p11" "$RAW/ext4-dev-control-p11-Standard.json"
```

## 4. Control-P1・MVP 全体の非回帰（実 `ext4` ＋ カーネル `tmpfs`）

```bash
# D-33 プローブ群（R01, R02, R03, D33-A01 rootmove）
$PY audit/control-p1-d33/probe_r01.py "$EXT4_WORK/r01" "$RAW/ext4-r01-Standard.json"
$PY audit/control-p1-d33/probe_r02.py "$EXT4_WORK/r02" "$RAW/ext4-r02-Standard.json"
$PY audit/control-p1-d33/probe_r03.py "$EXT4_WORK/r03" "$RAW/ext4-r03-Standard.json"
$PY audit/control-p1-d33/probe_rootmove.py "$EXT4_WORK/rootmove" "$RAW/ext4-rootmove-Standard.json"

# PR #15〜#17 固定耐久性プローブ 9/9
git show 92b8b07c015a348f7e9748563d44bda3ed563c11:audit/control-p1-independent/durability.py > "$EXT4_WORK/pr15.py"
git show 86d4596c4ffd7c06719964332f4a2da2cca2f216:audit/control-p1-reaccept/commit_boundaries.py > "$EXT4_WORK/pr16.py"
git show 8cf4029fc45347b77aaf62ee038833394d6e9cb5:audit/control-p1-ledger-reaccept/durability_edges.py > "$EXT4_WORK/pr17.py"
PYTHONPATH=backend $PY "$EXT4_WORK/pr15.py" Standard "$RAW/ext4-pr15-Standard.json"
PYTHONPATH=backend $PY "$EXT4_WORK/pr16.py" Standard "$RAW/ext4-pr16-Standard.json"
PYTHONPATH=backend $PY "$EXT4_WORK/pr17.py" Standard "$RAW/ext4-pr17-Standard.json"

# 開発者障害注入 15/15・並行排他 7/7・状態機械 130 遷移・並行公開
PYTHONPATH=backend $PY scripts/cp1_fault_injection_harness.py "$RAW/ext4-cp1-fault-Standard.json"
PYTHONPATH=backend $PY scripts/cp1_concurrency_harness.py "$RAW/ext4-cp1-conc-Standard.json"
PYTHONPATH=backend $PY scripts/qa2_state_machine_scan.py "$RAW/ext4-state-Standard.json"
git show 8cf4029fc45347b77aaf62ee038833394d6e9cb5:audit/final-mvp/concurrent_publication.py > "$EXT4_WORK/concurrent_pub.py"
PYTHONPATH=backend $PY "$EXT4_WORK/concurrent_pub.py" Standard "$RAW/ext4-concurrent-Standard.json"

# 合成 7 シナリオ数値オラクル（92,445 比較）、実 Chromium 7 シナリオ、停止画面（MISSING / STORAGE_LOCKED）
git worktree add --detach "$EXT4_WORK/wt-pr2" d271efc0d139476f11804276313680c859fc0e6b
git show e22db740e05552984e2a27495a408e388122c0ae:audit/reaudit/matrix.py > "$EXT4_WORK/matrix.py"
git show e22db740e05552984e2a27495a408e388122c0ae:audit/reaudit/browser.cjs > "$EXT4_WORK/browser.cjs"
git show 985c7dacdb162ff1a0296dd0c38cc1822961cee0:audit/pr8-556b346/stop.cjs > "$EXT4_WORK/stop.cjs"
git show fc78272b2ecf40fe726e63b83500fa61114e76c1:audit/pr8-ac60bd6/startup_order.py > "$EXT4_WORK/startup_order.py"
git show 8cf4029fc45347b77aaf62ee038833394d6e9cb5:audit/final-mvp/stop_browser.py > "$EXT4_WORK/stop_browser.py"

BASE_PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
CAND_PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
NSAD_CONTROL_STORAGE="$EXT4_WORK/base_var" PYTHONPATH="$EXT4_WORK/wt-pr2/backend" \
  $PY -m nsad_control --host 127.0.0.1 --port "$BASE_PORT" &
BASE_PID=$!
NSAD_CONTROL_STORAGE="$EXT4_WORK/cand_var" PYTHONPATH=backend \
  $PY -m nsad_control --host 127.0.0.1 --port "$CAND_PORT" &
CAND_PID=$!
$PY "$EXT4_WORK/matrix.py" "$EXT4_WORK/wt-pr2/audit/mvp/oracle.py" \
  "http://127.0.0.1:$BASE_PORT" "http://127.0.0.1:$CAND_PORT" \
  Standard "$RAW/ext4-matrix-Standard.json"
mkdir -p "$EXT4_WORK/browser_out"
QA_CHROMIUM=/path/to/chrome QA_PUPPETEER=/path/to/puppeteer-core QA_NO_SANDBOX=1 \
  node "$EXT4_WORK/browser.cjs" "http://127.0.0.1:$CAND_PORT" \
  "$RAW/ext4-matrix-Standard.json" "$EXT4_WORK/browser_out"
cp "$EXT4_WORK/browser_out/browser.json" "$RAW/ext4-browser-Standard.json"
kill "$BASE_PID" "$CAND_PID" 2>/dev/null || true

QA_CHROMIUM=/path/to/chrome QA_PUPPETEER=/path/to/puppeteer-core QA_NO_SANDBOX=1 \
  PYTHONPATH=backend $PY "$EXT4_WORK/stop_browser.py" \
  "$EXT4_WORK/startup_order.py" "$EXT4_WORK/stop.cjs" Standard "$RAW/ext4-stop-missing-Standard.json"
QA_CHROMIUM=/path/to/chrome QA_PUPPETEER=/path/to/puppeteer-core QA_NO_SANDBOX=1 \
  $PY audit/control-p1-d33/probe_locked_ui.py \
  "$EXT4_WORK/stop.cjs" "$EXT4_WORK/locked-ui" "$RAW/ext4-stop-locked-Standard.json"

# 静的境界・CLI 試験スイート（pytest / vitest / build / pip check / ruff）の生 JSON 記録
$PY audit/control-p2/probe_p2_auxiliary.py static-checks \
  --base-ref 6bd3a3f52739d72f617eeafafa5f40465130935c \
  --ruff-targets audit/control-p1-1 \
  --output "$RAW/ext4-static-and-tests.json"
```

## 5. 機械可読記録の集計・判定導出と後片付け

```bash
# 全生証拠から総合判定を導出（GO=0, NO-GO=1, INDETERMINATE=2）
$PY audit/control-p1-1/summarize.py \
  --require-static-tests \
  --compare-existing docs/qa/independent-control-p1-1/evidence.json \
  "$RAW" "$EXT4_WORK/reproduced_evidence.json"
git worktree remove --force "$EXT4_WORK/wt-pr2"
git worktree remove --force "$EXT4_WORK/wt-main"
rm -rf "$EXT4_WORK"
```

監査集計器自体の変異試験・否定試験・CLI パーサ契約検証は以下で実行する。

```bash
.venv/bin/python -m pytest -o addopts='' -q audit/test_summarizer_contracts.py
```

実 `Optimized` 経路は適格 CPU（AMD EPYC 9V74 等）でのみ選択されるが、現行の [`summarize.py`](summarize.py) は **`Standard` 経路のみを承認対象** とする（`GO` 時の `approved_routes` は常に `["Standard"]`）。ファイル名・ディレクトリ名・バイト／JSON ハッシュだけでは独立実行主体の来歴を証明できないため、`--optimized-raw-dir` による `Optimized` 承認経路は設けておらず、`--optimized-raw-dir` または `--require-route Optimized` を指定した場合は明示的に `INDETERMINATE`（終了コード `2`）で拒否する。CPU 適格性、`execution_info` による経路選択結果、および開発者提出の `Optimized` 記録整合性は診断情報としてのみ保持し、独立監査完了へ昇格させない。また `Standard` 経路についてもケース別の必須経路証拠（`execution_paths` 等）を検査し、欠損は `INDETERMINATE`（終了 `2`）、経路矛盾・意図しないフォールバックは `NO-GO`（終了 `1`）とする。
