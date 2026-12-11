# Control-P1 D-32 独立再受入監査の再実行

対象は PR #14 の `aae0491fd3c5b23b7b3a3d856ed59a705be05d7d`。固定 wheel を導入し、毎回使い捨ての保存領域を使う。Optimized を検証する場合は公開 META に両エンジンの実経路が出る適格ホストを使う。 [監査報告](../../docs/qa/independent-control-p1-ledger-reaccept/report.md)

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
out=$(mktemp -d)
for route in Standard Optimized; do
  .venv/bin/python audit/control-p1-ledger-reaccept/durability_edges.py "$route" "$out/edges-$route.json"
done
```

終了コード1は受入条件違反を示す。候補では、台帳の置換後に親ディレクトリの同期が終わる前と失敗した後の別プロセス一覧、実体側の親同期失敗後に別名で起動した場合、健全な別名で保存した直後の受理が失敗する。別名の実体エントリ消失は、同期されなかった1エントリだけの消失モデルで検証する。台帳の検査には実際の別プロセスを使う。子プロセスの操作拒否と保存領域の差分も検査する。

### 専用 tmpfs での独立再現

ローカル Docker イメージ `python:3.13.18-slim-bookworm` とハッシュ固定済みの Python 3.13 環境を使う。

```bash
for route in Standard Optimized; do
  docker run --rm --pull never --network none \
    --mount "type=bind,src=$PWD,dst=/repo,readonly" \
    --tmpfs /scratch:size=64m --env TMPDIR=/scratch --env NUMBA_CACHE_DIR=/tmp/numba \
    --env PYTHONDONTWRITEBYTECODE=1 --env PYTHONPATH=/repo/backend:/repo/.venv/lib/python3.13/site-packages \
    --env OPENBLAS_NUM_THREADS=1 --env OMP_NUM_THREADS=1 --env MKL_NUM_THREADS=1 \
    python:3.13.18-slim-bookworm python /repo/audit/control-p1-ledger-reaccept/durability_edges.py "$route" \
    >"$out/edges-tmpfs-$route.json"
done
```

### 既存監査の固定ハーネス

監査 #15 と #16 の HEAD を別作業ツリーに展開し、ルートを `qa15` と `qa16` に指定する。

```bash
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route"
  .venv/bin/python "$qa15/audit/control-p1-independent/durability.py" "$route" "$out/original-$route.json"
  .venv/bin/python "$qa16/audit/control-p1-reaccept/commit_boundaries.py" "$route" "$out/reaccept-$route.json"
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

実 ENOSPC、数値オラクル、Chromium、別プロセス復元と WebSocket の既存再実行手順を適用する。既存の数値オラクルの前に基準と候補の `/api/health` を確認する。 [#15 の固定手順](https://github.com/miosync-masa/NSAD-Control/blob/92b8b07c015a348f7e9748563d44bda3ed563c11/audit/control-p1-independent/README.md) · [#16 の固定手順](https://github.com/miosync-masa/NSAD-Control/blob/86d4596c4ffd7c06719964332f4a2da2cca2f216/audit/control-p1-reaccept/README.md)

健全な別名の回帰を前の候補と比較するには、`1d57e7673878fdfcb3ea5af00e0d177afc6e1302` の作業ツリーを `before` に指定し、候補作業ツリーから次を実行する。この前版では台帳が存在しないため、一覧と復元の結果を比較する。

```bash
for route in Standard Optimized; do
  PYTHONPATH="$before/backend" NSAD_GATE1_PATH="$route" .venv/bin/python - "$route" <<'PY'
import json
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

probe = runpy.run_path("audit/control-p1-ledger-reaccept/durability_edges.py")
with TemporaryDirectory() as temporary:
    result = probe["healthy_alias_immediate_restore"](Path(temporary), sys.argv[1])
    assert result["pass"], result
    print(json.dumps(result))
PY
done
```
