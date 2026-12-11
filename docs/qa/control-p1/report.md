# NSAD-Control — Control-P1 検証・非回帰報告および Codex 独立 QA 再実行手順

| 項目 | 内容 |
|---|---|
| 対象リポジトリ | `miosync-masa/NSAD-Control` |
| 起点（MVP 凍結基準） | `2f2470f9cd8113cdccaec636a54439d9c13c711f`（最終独立受入監査 PR #13 マージ後 `main` `3b93e7f4`） |
| 対象ブランチ | `feat/control-p1-persistence-concurrency` |
| 固定 wheel SHA-256 | `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（84 ファイル一致、`VERIFIED`、無変更） |
| 開発検証環境 | Ubuntu 24.04 / Linux 6.18.65 x86_64（Intel Xeon = `Standard` 経路適格・実 `Optimized` 非適格）、Python 3.13.18、Node 22、Chrome 158.0.8127.36、実 `ext4`（`/dev/vda`）および非特権マウント名前空間 `tmpfs` |
| 判定の位置付け | 開発側検証完了（**自己評価での最終 GO 宣言は行わず、実 `Optimized` 経路を含む最終承認を Codex 独立 QA へ委ねる**） |

---

## 1. 成果物一覧（§9 対応）

| 成果物 | パス |
|---|---|
| Control-P1 設計書（障害モデル・信頼境界・対応 FS/OS・保証範囲を含む） | [`docs/control_p1_design.md`](../../control_p1_design.md) |
| 永続化状態遷移モデル・追加不変条件（I-1〜I-8 維持＋I-9〜I-15） | [`docs/state_transition_model.md`](../../state_transition_model.md) |
| 設計判断記録（D-28〜D-32 追補）・API 契約仕様 | [`docs/design_decisions.md`](../../design_decisions.md)、[`docs/api_contract.md`](../../api_contract.md) |
| 永続化トランザクション・単一書き込み所有権実装 | [`backend/nsad_control/persistence.py`](../../../backend/nsad_control/persistence.py)、[`checkpoints.py`](../../../backend/nsad_control/checkpoints.py)、[`session.py`](../../../backend/nsad_control/session.py)、[`runner.py`](../../../backend/nsad_control/runner.py)、[`app.py`](../../../backend/nsad_control/app.py) |
| 電源断模擬・永続化障害注入ハーネス＋単体試験 | [`scripts/cp1_fault_injection_harness.py`](../../../scripts/cp1_fault_injection_harness.py)、[`backend/tests/test_cp1_persistence_faults.py`](../../../backend/tests/test_cp1_persistence_faults.py) |
| 独立 OS プロセス間排他検証ハーネス＋単体試験 | [`scripts/cp1_concurrency_harness.py`](../../../scripts/cp1_concurrency_harness.py)、[`backend/tests/test_cp1_concurrency.py`](../../../backend/tests/test_cp1_concurrency.py) |
| 機械可読試験結果（JSON） | [`cp1_fault_injection_results.json`](cp1_fault_injection_results.json)、[`cp1_concurrency_results.json`](cp1_concurrency_results.json)、[`mvp_numerical_oracle.json`](mvp_numerical_oracle.json)、[`mvp_state_machine_scan.json`](mvp_state_machine_scan.json)、[`mvp_concurrent_publication.json`](mvp_concurrent_publication.json)、[`mvp_chromium_results.json`](mvp_chromium_results.json) |

### 非変更境界の確認（§3）

以下の凍結対象に対する変更は **0 行（差分ゼロ）** である。

- NSAD 本体リポジトリ、数学的観測原理・アルゴリズム・閾値、固定 wheel ピン（[`deploy/nsad_pin.json`](../../../deploy/nsad_pin.json)）、ロックファイル・設定（`backend/pyproject.toml`、`backend/requirements*.lock`）
- 観測アダプター（[`backend/nsad_control/observer.py`](../../../backend/nsad_control/observer.py)）、出所照合（[`provenance.py`](../../../backend/nsad_control/provenance.py)）、合成系列・シナリオ定義（[`synthetic.py`](../../../backend/nsad_control/synthetic.py)・[`scenarios.py`](../../../backend/nsad_control/scenarios.py)）
- フロントエンド UI（`frontend/` 全体）、既存 MVP 試験（`backend/tests/test_*.py` 既存 7 ファイル）、および既存 MVP 監査証拠（`audit/`、`docs/qa/independent-*/`、`docs/qa/qa2/`）

### 独立監査 PR #15（`66ab195`）および PR #16（`1d57e76`）指摘への体系的解消（D-31・D-32）

| 指摘 ID | 根本原因 | 実装した不変条件レベルの修正 | 検証ケース |
|---|---|---|---|
| **CP1-M01**（親 `fsync` 失敗後の再保存） | `mkdir(checkpoints)` 成功後の `fsync(storage)` `EIO` で空ディレクトリが VFS に残り、再試行時に `ensure_durable_dir` が `exists()` で早期リターンして親 `storage` を再同期しなかった | [`ensure_durable_dir`](../../../backend/nsad_control/persistence.py) から未同期早期リターンを撤廃し、未同期親ディレクトリ追跡（`_UNSYNCED_PARENTS`）および `[boundary.parent..target]` 全階層への再 `fsync` バリアを常時実行 | PR #15 `durability.py`（`retry_unsynced_ancestor` pass）、`B9`、`test_cp1_m01_*` |
| **CP1-M02**（自動保存ローテーション途中 `SIGKILL` での `.prev-*` 削除） | `allow_replace=True` が既存確定 `00000200` を `.00000200.prev-<id>` に退避した直後に `SIGKILL` されると、復旧時の `remove_stale_staging` が `.staging-*` と同列に `.prev-*` も削除していた | [`reconcile_checkpoint_root`](../../../backend/nsad_control/checkpoints.py) を導入し、正規名 `name` が不在または不完全で `.prev-*` がマニフェスト・全ファイル SHA-256 検証を通過する場合は `.prev-*` → `name` へ原子的にロールバック復元＋`fsync` する（新 `name` の完全性と `fsync` 完了確認後にのみ `.prev-*` を退役削除） | PR #15 `durability.py`（`interrupted_auto_rotation` pass）、`B10`、`test_cp1_m02_*` |
| **CP1-M03**（`rename` 後 `fsync` 失敗プロセスの `SIGKILL` 後に新プロセスが未同期公開） | `INDETERMINATE` 隔離が旧プロセスのメモリ集合のみであり、新プロセス起動時に公開先ディレクトリの `fsync` を経ず `list_checkpoints` が VFS 上のエントリを掲載していた | 健全な新所有者の起動時（[`Runner.__init__`](../../../backend/nsad_control/runner.py)）に、`list_checkpoints` より**前**に [`reconcile_storage_durability`](../../../backend/nsad_control/checkpoints.py) で全階層を再調整・`fsync` し、起動時 `fsync` が失敗した場合は `STORAGE_IO_ERROR`（409）で停止して `checkpoints = []`（未確定保存の非公開）とする | PR #15 `durability.py`（`unsynced_publication_after_process_death` pass）、`B11`、`test_cp1_m03_*` |
| **CP1-R01**（`storage` ルート親 `fsync` 失敗＋`SIGKILL` 後に別プロセスが `storage.parent` を同期せず 200 を返す） | VFS 上に空の `storage/` が残るため次プロセスがルート作成経路を通らず、`ensure_durable_dir(..., boundary=storage)` の再同期バリアも `storage` 自身から始まって `storage.parent` を含んでいなかった | [`ensure_durable_dir`](../../../backend/nsad_control/persistence.py) の `boundary` 再同期チェーン先頭に `boundary.parent`（`storage.parent`）を含め、さらに新所有者の起動時 [`sync_storage_ancestors`](../../../backend/nsad_control/persistence.py) で `storage.parent`（および同一マウント上の書込可能上位祖先）を必ず `fsync`。親同期失敗継続時は `STORAGE_IO_ERROR`（409）で停止し非公開を維持 | PR #16 `commit_boundaries.py`（`cold_restart_after_root_parent_error` pass）、`B12`、`test_cp1_r01_*` |
| **CP1-R02**（所有者の `rename` 後・親 `fsync` 完了前に起動した `STORAGE_LOCKED` 競合プロセスが未確定保存を一覧掲載） | 非所有プロセスが保存領域を変更せず読み取る際、VFS 上の `checkpoints/` エントリから直接一覧を構築していたため、所有者の親 `fsync` 完了前（または `EIO` 失敗時）の保存が見えていた | 所有者が `fsync_dir_strict(checkpoints/)` 成功**後**にのみ確定公開台帳 `state/published-checkpoints.json` を原子的置換＋`fsync_dir_strict(state/)` で更新（[`record_published_checkpoint`](../../../backend/nsad_control/checkpoints.py)）し、[`list_checkpoints`](../../../backend/nsad_control/session.py) および [`Session.restore`](../../../backend/nsad_control/session.py) は当該台帳掲載 ID のみを公開・受理対象とする（`STORAGE_LOCKED` 側の書込ゼロを維持） | PR #16 `commit_boundaries.py`（`contender_during_unresolved_publication` pass）、`B13`、`test_cp1_r02_*` |
| **Minor / Harness** | ① ルート実行時の Ruff `I001` 3 件増加、② `control_p1_design.md` の `PersistenceIndeterminateError` 基底クラス記述、③ `B7` サブプロセス起動待機 `4s` | ① 凍結 `backend/pyproject.toml` を変更せず CP1 追加 3 ファイルのトップレベル import 構成を整理し両 CWD でエラー `0` 化、② 設計書の基底クラス記述を実装（`RevisionStateError` 派生）に統一、③ `B7` の `/api/health` 準備待機上限を `45s` に拡大 | `ruff check` 両経路、`B7` |

---

## 2. CP1-D 永続化・電源断障害注入検証結果（[`cp1_fault_injection_results.json`](cp1_fault_injection_results.json)）

実 `ext4`（`/overlay/var-lib-disk-mounts` on `/dev/vda`）および非特権マウント名前空間内の実カーネル容量制限 `tmpfs` を用いて検証を実施した。

1. **揮発ページ／ディレクトリキャッシュ破棄による電源断クラッシュシミュレーション（Alice / CrashMonkey 型モデル）**：
   - `SIGKILL` 単独では OS ページキャッシュが残存するため、`os.fsync` 未完了のファイルデータおよび親ディレクトリ `os.fsync` 未完了のディレクトリエントリ（新規作成された祖先ディレクトリ・`rename`・`replace`・`link`・`unlink`）を不揮発ディスク像から揮発消失（および未同期 `rename` の先行適用を模擬）させる 2 層クラッシュモデルで全 **298 永続化システムコール境界・596 クラッシュ像**を評価した。
   - すべての固有ディスク像（21 像）に対して独立バックエンドを起動し、① 未封印・半端なチェックポイントの誤公開・誤受理が **0 件**であること、② 確定通知後の保存物・発番記録が揮発キャッシュ全破棄後も **100% 復元（HTTP 200）**できること、③ 復旧後の発番で既確定リビジョンの再使用が **0 件**であることを確認した。
2. **実 Linux カーネル `ENOSPC` 検証**：
   - `unshare -Ur -m` 上で `mount -t tmpfs -o size=6M` をマウントし、初回チェックポイント確定後に残容量をバラストで埋め尽くして実カーネル `ENOSPC` を発生させた。手動保存は `ABORTED`（HTTP 503）としてステージング残骸ゼロで中断し、既存の確定チェックポイントが無傷で、容量解放後に復元・再保存とも HTTP 200 で成功することを確認した。
3. **全境界障害ケース（15 ケース全合格）**：
   - `B1`：短い書き込み（short write）即時検出（HTTP 503）・既存保存の完全保全
   - `B2`：ファイル `fsync` `EIO` 時の手動保存 503 中断、および後方シーク再通過時の `auto` / `scripted` 失敗隔離（既存の確定 `auto/00000200` を先行削除せず無傷で保全）
   - `B3`：`rename` 前のステージングディレクトリ `fsync` `EIO`（ディレクトリ `fsync` 失敗の `suppress` 廃止確認、HTTP 503）
   - `B4a`：`rename` 自体の `EIO` 失敗（`ABORTED` → HTTP 503、ステージング残骸ゼロ、ランナー健全維持）
   - `B4b`：**`rename` 成立後の親ディレクトリ `fsync` `EIO`（`INDETERMINATE` → HTTP 409）**：保存成功（200）を返さず、`checkpoint_saved` を記録せず、`GET /api/checkpoints`・`status.checkpoints`・`list_checkpoints` に未確定保存を公開せず、ランナーが `PERSISTENCE_INDETERMINATE` フェイルクローズ停止状態（以後の全変更 POST 409）へ遷移することを確認
   - `B5a`：後方 `seek` 時の発番一時ファイル書込 `ENOSPC`（`ABORTED` → HTTP 503）：セッション位置 `head`・タイムライン・メモリ上の `rev` が一切変更されないことを確認
   - `B5b`：発番 `os.replace` 成立後の `state/` ディレクトリ `fsync` `EIO` → `PERSISTENCE_INDETERMINATE`（HTTP 409）停止ラッチ
   - `B6`：破損封印鍵（16 バイト）置換時の一時鍵書込 `ENOSPC` で元の破損鍵ファイルが消失・移動されないことを確認
   - `B7`：保存成功通知境界での実サブプロセス `SIGKILL` と残留 `.staging-*` からの別プロセス健全復旧・復元（HTTP 200、準備待機上限 45 秒）
   - `B8`：未使用領域での初回 `rev 0` 公開前中断時に `.revision-initialized` がロールバックされ `FRESH` が維持されることを確認
   - `B9`（**CP1-M01 回帰**）：初回 `mkdir(checkpoints)` 直後の親 `storage` `fsync` `EIO`（HTTP 503）後の再試行で、HTTP 200 返却前に親 `storage` と `checkpoints` の双方への `fsync` が完了し別プロセス復元できることを確認
   - `B10`（**CP1-M02 回帰**）：自動保存ローテーション退避直後の `SIGKILL`（`.00000200.prev-*`＋`.00000200.staging-*` 混在）から別プロセス起動・手動保存復元時に、確定済み `.prev-*` が `auto/00000200` へ無傷で復元・同期されることを確認
   - `B11`（**CP1-M03 回帰**）：`rename` 後 `checkpoints/` `fsync` `EIO`（409）直後の `SIGKILL` に対し、① 新プロセス起動時も `EIO` が継続する場合は `STORAGE_IO_ERROR`（409）で停止し一覧公開件数を `0` に保つこと、② `fsync` が成功する場合は一覧掲載前に `storage`・チェックポイントディレクトリ・`checkpoints/` を `fsync` した上で公開・復元（HTTP 200）できることを確認
   - `B12`（**CP1-R01 回帰**）：新規 `mkdir(storage)` 直後の `fsync(storage.parent)` `EIO`＋`SIGKILL` に対し、① 次プロセスでも `storage.parent` の `EIO` が継続する場合は `STORAGE_IO_ERROR`（409）で停止し発番・開始・公開を拒否すること、② `EIO` 解消後は新所有者が `storage.parent` を `fsync` してから保存 HTTP 200・復元 HTTP 200 を返すことを確認
   - `B13`（**CP1-R02 回帰**）：所有者が 2 件目の `os.rename(staging, final)` を実行し `fsync_dir_strict(checkpoints/)` が完了する前に別プロセスが `STORAGE_LOCKED` で起動した際、競合側の `GET /api/checkpoints`・`GET /api/session` の双方に未確定の 2 件目が一切掲載されず（確定済み 1 件目のみ掲載、復元 POST は 409）、所有者も `EIO` 後に 2 件目を非公開（409）とすることを確認

---

## 3. CP1-D 独立 OS プロセス間排他検証結果（[`cp1_concurrency_results.json`](cp1_concurrency_results.json)）

すべて独立した OS プロセス（`subprocess`）を用いて実 `ext4` 上で検証し、全 7 ケースが合格した。

1. `C1`：未使用新規保存領域への 2 プロセス同時起動 — 勝者 1 プロセスのみ `OWNED` 稼働、敗者プロセスは `STORAGE_LOCKED` となり全 9 変更 POST を HTTP 409 で拒否。
2. `C2`：稼働中保存領域への第 2 プロセス起動・全 9 POST 試行・終了前後、および MVP 停止状態（`revision.json` 欠損＋16B 破損鍵＋残留ステージング）の起動・全 9 POST 試行・終了前後で、保存領域ツリー全体（パス・SHA-256・サイズ・モード・inode・ディレクトリ `mtime_ns`）の**差分が完全ゼロ**であることを確認。
3. `C3`：破損鍵退避・残留 `.staging-*` 5 件・残留 `.revision-*.tmp` を含む起動メンテナンス中の 3 プロセス同時競合 — 1 プロセスのみが単一パスの掃除と 32B 鍵再生成（`.damaged-*` 1 件のみ）を完了し、他 2 プロセスは `STORAGE_LOCKED` で安全停止。
4. `C4_C5`：後方シーク連続発番・手動／台本保存・復元中の稼働バックエンドに対し、外部 3 ワーカープロセスが `RevisionCounter.next()`・`ensure_seal_key()`・`Runner()` を連続試行 — 外部試行（計 108 回）は **100% `StorageOwnershipError("STORAGE_LOCKED")` で拒否**され、所有者側の全保存物が単調増加リビジョンで HTTP 200 復元可能。
5. `C6`：未保存リビジョン発行後のロック所有者への `SIGKILL` → 新プロセスが残留ロックなしで即時所有権を引き継ぎ、既発行値を超える新リビジョンで復元し、旧リビジョン指定操作を HTTP 409 で拒否。
6. `C7`：`POST /api/system/restart`（`os.execv`）による所有権引き継ぎ中の外部競合プロセス起動 — 引き継ぎ後も書き込み所有者は厳密に 1 プロセスのみ（敗者は `STORAGE_LOCKED` 409）であり、勝者で既存チェックポイントが HTTP 200 復元可能。
7. `C8`：シンボリックリンクおよび相対別名パス（`nested/../real_var/.`）経由の二重起動が同一カーネル inode `flock` で `STORAGE_LOCKED`（409・差分ゼロ）となること、リンク先不在の壊れたシンボリックリンクがリンク先を作成せず `INVALID_STORAGE_ROOT`（409）で停止すること、および稼働中の外部ディレクトリ差し替え（`mv real_var real_var_moved && mkdir real_var`）が次の変更操作で直ちに `OWNERSHIP_LOST`（409・新ディレクトリへの書込ゼロ）として検知されることを確認。

---

## 4. MVP 非回帰検証結果（§8 対応）

| 検証項目 | MVP 承認基準 | Control-P1 実測結果（`Standard` 経路） | 証拠ファイル |
|---|---|---|---|
| 独立数値オラクル | 7 シナリオ・各 92,445 比較・不一致 0 | **7 シナリオ・92,445 比較・不一致 0** | [`mvp_numerical_oracle.json`](mvp_numerical_oracle.json) |
| 状態機械走査 | 130 遷移・失敗 0 | **130 遷移・失敗 0**（手動復元 37・台本復元 3・疎リビジョン台本復元 1・自動基点検証 63・改ざん拒否 6・停止検証 4） | [`mvp_state_machine_scan.json`](mvp_state_machine_scan.json) |
| 並行公開整合（PR #13） | 通知直後待機下の HTTP/WS 集計一致 | **不一致 0・合格** | [`mvp_concurrent_publication.json`](mvp_concurrent_publication.json) |
| 実 Chromium UI 検証 | 全 7 シナリオ＋停止画面ロックアウト | **全 7 シナリオ合格**（Stage 2 遡及 6 行・WS 切断再接続・エラー 0）＋**`STORAGE_LOCKED` および `MISSING` 停止画面とも全操作無効・クリック時 POST 0 件** | [`mvp_chromium_results.json`](mvp_chromium_results.json) |
| バックエンド試験 | 既存全 110 件維持 | **全 125 件合格**（既存 MVP 110 件＋新規 Control-P1 15 件） | `pytest backend/tests` |
| フロントエンド試験・ビルド | 既存全 7 件維持 | **全 7 件合格**・本番ビルド成功 | `npm --prefix frontend test -- --run` |
| 状態遷移不変条件 | I-1〜I-8 維持＋I-9〜I-15 追加 | **I-1〜I-15 全成立** | [`docs/state_transition_model.md`](../../state_transition_model.md) |
| 固定 wheel ピン | SHA-256 不変 | `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（`VERIFIED`） | [`deploy/nsad_pin.json`](../../../deploy/nsad_pin.json) |

> **実 `Optimized` 経路および実ストレージ検証に関する引き継ぎ事項**：本開発 VM は Intel Xeon 環境であるため、NSAD の実行経路判定仕様に基づき `Standard` 経路での検証を実施した。実 `Optimized` 適格 CPU（AMD EPYC 等）における `Standard`／実 `Optimized` 両経路での独立再試験（独立監査 PR #15 の `durability.py` および PR #16 の `commit_boundaries.py` を含む）は Codex 独立 QA 環境へ引き継ぐ。

---

## 5. Codex 独立 QA 向け再実行手順

```bash
# 1. セットアップとフロントエンド検証
NSAD_CONTROL_DEV=1 scripts/setup.sh
npm --prefix frontend test -- --run
npm --prefix frontend run build

# 2. 静的検査・依存整合・固定 wheel 由来確認（CI と同じ backend 起点でエラー 0 件）
.venv/bin/pip check
(cd backend && ../.venv/bin/ruff check . ../scripts/cp1_fault_injection_harness.py ../scripts/cp1_concurrency_harness.py)

# 3. Standard / 実 Optimized 両経路での Control-P1 ハーネス・状態機械・並行公開・全バックエンド試験
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH=$route
  .venv/bin/python scripts/cp1_fault_injection_harness.py "$out/cp1-faults-$route.json"
  .venv/bin/python scripts/cp1_concurrency_harness.py "$out/cp1-concurrency-$route.json"
  .venv/bin/python scripts/qa2_state_machine_scan.py "$out/state-machine-$route.json"
  .venv/bin/python audit/final-mvp/concurrent_publication.py "$route" "$out/concurrent-pub-$route.json"
  .venv/bin/pytest -q backend/tests
done
```

加えて、独立監査 PR #16 の `commit_boundaries.py`、独立監査 PR #15 の `durability.py`・`lease_recovery.py`・`kernel_enospc.py`、および既存の独立監査ハーネス（PR #2 `oracle.py` 92,445 比較、PR #4 `browser.cjs` 実 Chromium 7 シナリオ、PR #11 `stop.cjs` 停止画面検証）を `Standard`／実 `Optimized` の両経路で実行できる。
