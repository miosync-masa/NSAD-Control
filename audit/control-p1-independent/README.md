# Control-P1 独立監査の再実行

[監査報告](../../docs/qa/independent-control-p1/report.md) · [機械可読結果](../../docs/qa/independent-control-p1/evidence.json)

監査対象は PR #14 の `66ab19528746f91662449ac80ccab3125ceaabba`。この監査ブランチの候補との差分は証拠と検査コードのみ。Python 3.13、Node 22、実 Optimized の適格ホスト、および実ブラウザ検証には Chromium と Puppeteer が必要。各試験は専用のローカル一時領域を使う。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route"
  .venv/bin/python audit/control-p1-independent/durability.py "$route" "$out/independent-$route.json"
  .venv/bin/python scripts/cp1_concurrency_harness.py "$out/concurrency-$route.json"
  .venv/bin/python scripts/cp1_fault_injection_harness.py "$out/fault-$route.json"
  .venv/bin/python scripts/qa2_state_machine_scan.py "$out/state-$route.json"
  .venv/bin/python audit/final-mvp/concurrent_publication.py "$route" "$out/publication-$route.json"
  .venv/bin/pytest -q backend/tests
done
npm --prefix frontend test -- --run
npm --prefix frontend run build
.venv/bin/pip check
```

`durability.py` の終了コードは受入条件違反時に 1。候補では両経路で三件を検知する。各試験の前に CORE／Phase 2 の実経路を確認するため、Optimized 要求が Standard にフォールバックした場合は試験自体が失敗する。

B7 のランナー起動待ちが打ち切られた場合は、子プロセスの `/api/health` を最大 45 秒待つ外側のラッパーで再実行できる。元の試験の処理、条件、期待値は変更しない。非特権名前空間が使えない場合、ローカル Docker イメージ `python:3.13.18-slim-bookworm` と専用 tmpfs で元の ENOSPC 試験コードを実行する。追加の検査は実経路の照合。

```bash
for route in Standard Optimized; do
  NSAD_GATE1_PATH="$route" .venv/bin/python audit/control-p1-independent/fault_ready.py "$out/fault-barrier-$route.json"
  .venv/bin/python audit/control-p1-independent/kernel_enospc.py "$route" "$out/kernel-$route.json"
done
```

## 既存の独立オラクル

以下のコミットをそれぞれ別の作業ツリーに置く。#2 のツリーでも固定 wheel をインストールする。

| 監査 | 固定コミット | 使用ファイル |
| --- | --- | --- |
| [#2](https://github.com/miosync-masa/NSAD-Control/pull/2) | `d271efc0d139476f11804276313680c859fc0e6b` | `audit/mvp/{oracle.py,operations.py}` |
| [#4](https://github.com/miosync-masa/NSAD-Control/pull/4) | `e22db740e05552984e2a27495a408e388122c0ae` | `audit/reaudit/{matrix.py,browser.cjs}` |
| [#11](https://github.com/miosync-masa/NSAD-Control/pull/11) | `985c7dacdb162ff1a0296dd0c38cc1822961cee0` | `audit/pr8-556b346/{probe.py,stop.cjs}` |
| [#12](https://github.com/miosync-masa/NSAD-Control/pull/12) | `fc78272b2ecf40fe726e63b83500fa61114e76c1` | `audit/pr8-ac60bd6/startup_order.py` |
| [#13](https://github.com/miosync-masa/NSAD-Control/pull/13) | `f196c091090adad307e2ae4dbf2d4ca0e927a21b` | `audit/final-mvp/{concurrent_publication.py,stop_browser.py}`（候補ブランチに収録済み） |

各実経路について、同じ `NSAD_GATE1_PATH` を #2 の基準サーバー、候補サーバー、`matrix.py` のプロセスに設定する。両サーバーは別々の `NSAD_CONTROL_STORAGE` と `NSAD_CONTROL_PORT` を指定して `.venv/bin/python -m nsad_control` で開始する。Chromium 検証では候補サーバーをフロントエンドのビルド後に起動する。

```bash
# pr2, pr4, pr11, pr12 に対応する作業ツリーの絶対パスを設定する。
# candidate_url と baseline_url はそれぞれ起動済みのループバック URL。
export QA_CHROMIUM=/usr/bin/chromium
# Puppeteer を専用のディレクトリに導入した場合、QA_PUPPETEER にモジュールのパスを指定。
.venv/bin/python "$pr4/audit/reaudit/matrix.py" "$pr2/audit/mvp/oracle.py" \
  "$baseline_url" "$candidate_url" "$NSAD_GATE1_PATH" "$out/matrix-$NSAD_GATE1_PATH.json"
mkdir -p "$out/browser-$NSAD_GATE1_PATH"
node "$pr4/audit/reaudit/browser.cjs" "$candidate_url" \
  "$out/matrix-$NSAD_GATE1_PATH.json" "$out/browser-$NSAD_GATE1_PATH"
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route"
  .venv/bin/python "$pr12/audit/pr8-ac60bd6/startup_order.py" "$route" "$out/readonly-$route.json"
  .venv/bin/python audit/final-mvp/stop_browser.py "$pr12/audit/pr8-ac60bd6/startup_order.py" \
    "$pr11/audit/pr8-556b346/stop.cjs" "$route" "$out/missing-$route.json"
  .venv/bin/python audit/control-p1-independent/lease_recovery.py "$pr2/audit/mvp/operations.py" \
    "$pr11/audit/pr8-556b346/probe.py" "$pr12/audit/pr8-ac60bd6/startup_order.py" "$route" "$out/lease-$route.json"
done
```
