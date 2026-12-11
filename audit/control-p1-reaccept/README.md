# Control-P1 差分再受入監査の再実行

対象は PR #14 の `1d57e7673878fdfcb3ea5af00e0d177afc6e1302`。Python 3.13 と製品固定 wheel を使う。Optimized の測定には実経路を選択できるホストが必要。検査は使い捨てのローカル一時領域を使う。 [監査報告](../../docs/qa/independent-control-p1-reaccept/report.md)

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
out=$(mktemp -d)
for route in Standard Optimized; do
  .venv/bin/python audit/control-p1-reaccept/commit_boundaries.py "$route" "$out/new-$route.json"
done
```

候補では、通常の入れ子の保存領域作成は成功する。実際の `SIGKILL` と障害注入を組み合わせた保存ルートの復旧、および所有者の親同期が完了する前に起動した別プロセスからの一覧照合は失敗する。終了コード 1 とケース別 JSON を検査する。CORE／Phase 2 の実経路は `/api/session/meta` を参照する。親ルートの揮発消失のモデルは、確定を返した後に未同期のリンク一つだけが消えた状態を作る。

### カーネル tmpfs

overlayfs に加え、ローカル Docker の使い捨て 64 MiB tmpfs 上で同じコードを実行できる。下の例はローカルイメージ `python:3.13.18-slim-bookworm` と Python 3.13 の wheel インストール環境を使う。ストレージ以外のソースは読み取り専用でバインドする。

```bash
for route in Standard Optimized; do
  docker run --rm --pull never --network none \
    --mount "type=bind,src=$PWD,dst=/repo,readonly" \
    --tmpfs /scratch:size=64m --env TMPDIR=/scratch --env NUMBA_CACHE_DIR=/tmp/numba \
    --env PYTHONDONTWRITEBYTECODE=1 --env PYTHONPATH=/repo/backend:/repo/.venv/lib/python3.13/site-packages \
    --env OPENBLAS_NUM_THREADS=1 --env OMP_NUM_THREADS=1 --env MKL_NUM_THREADS=1 \
    python:3.13.18-slim-bookworm python /repo/audit/control-p1-reaccept/commit_boundaries.py "$route" \
    >"$out/new-tmpfs-$route.json"
done
```

### 既存の監査スイート

独立監査 #15 の固定コミット `92b8b07c015a348f7e9748563d44bda3ed563c11` を別作業ツリーに置き、そのルートを `qa15` に指定する。候補の Python で元の `durability.py` を変更せず実行する。 [独立監査 #15 の全再実行手順](https://github.com/miosync-masa/NSAD-Control/blob/92b8b07c015a348f7e9748563d44bda3ed563c11/audit/control-p1-independent/README.md)

```bash
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route"
  .venv/bin/python "$qa15/audit/control-p1-independent/durability.py" "$route" "$out/original-$route.json"
  .venv/bin/python scripts/cp1_fault_injection_harness.py "$out/fault-$route.json"
  .venv/bin/python scripts/cp1_concurrency_harness.py "$out/concurrency-$route.json"
  .venv/bin/python scripts/qa2_state_machine_scan.py "$out/state-$route.json"
  .venv/bin/python audit/final-mvp/concurrent_publication.py "$route" "$out/publication-$route.json"
  .venv/bin/pytest -q backend/tests
done
npm --prefix frontend test -- --run
npm --prefix frontend run build
(cd backend && ../.venv/bin/ruff check . ../scripts/cp1_fault_injection_harness.py ../scripts/cp1_concurrency_harness.py)
```

非特権のマウント名前空間が使えない実行環境では、#15 の `kernel_enospc.py` の試験本体を候補作業ツリーに向けて起動する。元スクリプトと候補スクリプトはそのまま使用し、`ROOT` だけを現在の候補ディレクトリへ向ける。

```bash
for route in Standard Optimized; do
  .venv/bin/python - "$qa15" "$route" "$out/kernel-$route.json" <<'PY'
import runpy
import sys
from pathlib import Path

audit = Path(sys.argv.pop(1)) / "audit/control-p1-independent/kernel_enospc.py"
main = runpy.run_path(str(audit))["main"]
main.__globals__["ROOT"] = Path.cwd()
main()
PY
done
```

数値オラクルと実 Chromium の 7 シナリオ、隔離時 UI、冷間復元および WebSocket 照合には #15 の手順に記載した固定版ハーネスを使用する。各サーバーの `/api/health` を確認してから数値オラクルを始める。
