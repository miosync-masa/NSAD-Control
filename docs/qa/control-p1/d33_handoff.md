# Control-P1 D-33 修正の独立監査への引き継ぎ

実装起点は PR #14 の `aae0491fd3c5b23b7b3a3d856ed59a705be05d7d`。監査 PR #17 の3所見を対象とする。セッション状態・チェックポイントのフォーマット、固定 NSAD wheel、依存ロック、観測アダプターと UI は同じものを使用する。 [監査 #17](https://github.com/miosync-masa/NSAD-Control/pull/17) · [D-33](../../design_decisions.md#L223)

| 所見 | 修正 | 再確認する境界 |
| --- | --- | --- |
| CP1-R01・別名経由 | 所有リースと同一 inode の実体パスで、保存領域とその親を同期する。後続の書き込み前には設定パスも照合する。 | 実体親の同期 EIO 後に別名から起動する場合。継続 EIO は409、解消後は発番と保存を許可。稼働中の設定リンク差し替えは `OWNERSHIP_LOST`。 |
| CP1-R02・台帳同期境界 | 公開先と台帳の親を同期した後にのみ、`state/checkpoint-list.json` を原子的に置換する。競合側はこのスナップショットのみを読む。 | 台帳置換後の同期前と EIO 直後には確定済みの旧一覧が見える。健全な次の所有者は再確定後に一覧を再構築する。 |
| CP1-R03 | 手動・台本保存はトランザクションから明示的に公開し、別名と実体の文字列比較を保存種別の判定から除いた。 | 健全な別名からの手動保存200の直後に、REST と status の一覧、同じ ID の復元200が成立。 |

公開スナップショットは再構築可能なビューである。ビューの置換を公開の境界とし、耐久性は先に確定した台帳と保存データで保証する。停電等でビューのディレクトリエントリが失われると、健全な新所有者が再確定を終えるまで非所有読取側の一覧は旧状態または空になる。旧版の台帳だけを持つ保存領域も健全な所有者が起動時に移行する。発番不信・競合時に読み取り側が状態を書き換えることはない。

## 実装担当の検証

開発検証は AMD EPYC 9V74、Linux 6.18.64、Python 3.13.18、OPENBLAS／OMP／MKL 各1で実行した。両経路とも CORE と Phase 2 の実選択を公開 META で確認した。固定 wheel SHA-256 は `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`。

- 監査 #15〜#17 の固定再現コードは、Standard／実 Optimized で各9/9。#17 の3ケースは専用 tmpfs でも各3/3。
- 障害注入は各15/15、プロセス間排他は各7/7。揮発消失モデルは各310境界・620像を構成し、重複を除いた23状態から起動して15件の復元と3件の確定点を検証した。専用6 MiB tmpfs の実 ENOSPC も両経路で通過した。
- 台帳と親の同期の直後、公開スナップショット置換の直前に所有者を実際に SIGKILL した。直前の競合プロセスおよび終了後の読取は前回の確定一覧を返し、健全な次の所有者は再確定後に新保存を HTTP 200 で復元した。両経路で実施した。
- 状態機械は各130遷移で失敗0。並行公開の整合、および健全な別プロセスへの手動・台本保存の復元と WebSocket 全件再同期が通過した。MISSING／STORAGE_LOCKED の停止画面では書き込み操作が無効で、保存領域差分はゼロだった。
- 数値オラクルは各7シナリオで92,445件比較し、不一致0。実 Chromium は各7/7シナリオ、Stage 2 遡及各6行、画面エラー0。フロントエンド試験は7/7でビルド成功。CI と同じ起点の Ruff と依存整合チェックも通過した。

物理電源断と実 ext4 上の追試は実施していない。overlayfs と専用 tmpfs の実 OS プロセス試験、およびカーネルの容量枯渇を使用した。クラッシュ像は揮発データを失うモデルである。最終受入の判定は独立監査に委ねる。

## 再実行

監査 #15・#16・#17 の HEAD をそれぞれ別作業ツリーに取得し、ルートを `qa15`、`qa16`、`qa17` に設定する。実行は製品修正ブランチのルートから行う。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route"
  .venv/bin/python "$qa15/audit/control-p1-independent/durability.py" "$route" "$out/pr15-$route.json"
  .venv/bin/python "$qa16/audit/control-p1-reaccept/commit_boundaries.py" "$route" "$out/pr16-$route.json"
  .venv/bin/python "$qa17/audit/control-p1-ledger-reaccept/durability_edges.py" "$route" "$out/pr17-$route.json"
  .venv/bin/python scripts/cp1_fault_injection_harness.py "$out/fault-$route.json"
  .venv/bin/python scripts/cp1_concurrency_harness.py "$out/concurrency-$route.json"
  .venv/bin/python scripts/qa2_state_machine_scan.py "$out/state-$route.json"
  .venv/bin/python audit/final-mvp/concurrent_publication.py "$route" "$out/publication-$route.json"
  .venv/bin/pytest -q backend/tests
done
npm --prefix frontend test -- --run
npm --prefix frontend run build
```

数値オラクル、Chromium、別プロセス復元の固定版オラクルと起動方法は既存監査手順に従う。 [監査 #15](https://github.com/miosync-masa/NSAD-Control/blob/92b8b07c015a348f7e9748563d44bda3ed563c11/audit/control-p1-independent/README.md) · [監査 #16](https://github.com/miosync-masa/NSAD-Control/blob/86d4596c4ffd7c06719964332f4a2da2cca2f216/audit/control-p1-reaccept/README.md) · [監査 #17](https://github.com/miosync-masa/NSAD-Control/blob/8cf4029fc45347b77aaf62ee038833394d6e9cb5/audit/control-p1-ledger-reaccept/README.md)
