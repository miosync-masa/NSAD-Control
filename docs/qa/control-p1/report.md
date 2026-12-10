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
| 設計判断記録（D-28〜D-30 追補）・API 契約仕様 | [`docs/design_decisions.md`](../../design_decisions.md)、[`docs/api_contract.md`](../../api_contract.md) |
| 永続化トランザクション・単一書き込み所有権実装 | [`backend/nsad_control/persistence.py`](../../../backend/nsad_control/persistence.py)、[`checkpoints.py`](../../../backend/nsad_control/checkpoints.py)、[`session.py`](../../../backend/nsad_control/session.py)、[`runner.py`](../../../backend/nsad_control/runner.py)、[`app.py`](../../../backend/nsad_control/app.py) |
| 電源断模擬・永続化障害注入ハーネス＋単体試験 | [`scripts/cp1_fault_injection_harness.py`](../../../scripts/cp1_fault_injection_harness.py)、[`backend/tests/test_cp1_persistence_faults.py`](../../../backend/tests/test_cp1_persistence_faults.py) |
| 独立 OS プロセス間排他検証ハーネス＋単体試験 | [`scripts/cp1_concurrency_harness.py`](../../../scripts/cp1_concurrency_harness.py)、[`backend/tests/test_cp1_concurrency.py`](../../../backend/tests/test_cp1_concurrency.py) |
| 機械可読試験結果（JSON） | [`cp1_fault_injection_results.json`](cp1_fault_injection_results.json)、[`cp1_concurrency_results.json`](cp1_concurrency_results.json)、[`mvp_numerical_oracle.json`](mvp_numerical_oracle.json)、[`mvp_state_machine_scan.json`](mvp_state_machine_scan.json)、[`mvp_concurrent_publication.json`](mvp_concurrent_publication.json)、[`mvp_chromium_results.json`](mvp_chromium_results.json) |

### 非変更境界の確認（§3）

以下の凍結対象に対する変更は **0 行（差分ゼロ）** である。

- NSAD 本体リポジトリ、数学的観測原理・アルゴリズム・閾値、固定 wheel ピン（[`deploy/nsad_pin.json`](../../../deploy/nsad_pin.json)）
- 観測アダプター（[`backend/nsad_control/observer.py`](../../../backend/nsad_control/observer.py)）、合成系列・シナリオ定義（[`synthetic.py`](../../../backend/nsad_control/synthetic.py)・[`scenarios.py`](../../../backend/nsad_control/scenarios.py)）
- フロントエンド UI（`frontend/` 全体）および既存 MVP 監査証拠（`audit/`、`docs/qa/independent-*/`、`docs/qa/qa2/`）

---

## 2. CP1-D 永続化・電源断障害注入検証結果（[`cp1_fault_injection_results.json`](cp1_fault_injection_results.json)）

実 `ext4`（`/overlay/var-lib-disk-mounts` on `/dev/vda`）および非特権マウント名前空間内の実カーネル容量制限 `tmpfs` を用いて検証を実施した。

1. **揮発ページ／ディレクトリキャッシュ破棄による電源断クラッシュシミュレーション（Alice / CrashMonkey 型モデル）**：
   - `SIGKILL` 単独では OS ページキャッシュが残存するため、`os.fsync` 未完了のファイルデータおよび親ディレクトリ `os.fsync` 未完了のディレクトリエントリ（新規作成された祖先ディレクトリ・`rename`・`replace`・`link`・`unlink`）を不揮発ディスク像から揮発消失（および未同期 `rename` の先行適用を模擬）させる 2 層クラッシュモデルで全 **201 永続化システムコール境界・402 クラッシュ像**を評価した。
   - すべての固有ディスク像に対して独立バックエンドを起動し、① 未封印・半端なチェックポイントの誤公開・誤受理が **0 件**であること、② 確定通知後の保存物・発番記録が揮発キャッシュ全破棄後も **100% 復元（HTTP 200）**できること、③ 復旧後の発番で既確定リビジョンの再使用が **0 件**であることを確認した。
2. **実 Linux カーネル `ENOSPC` 検証**：
   - `unshare -Ur -m` 上で `mount -t tmpfs -o size=6M` をマウントし、初回チェックポイント確定後に残容量をバラストで埋め尽くして実カーネル `ENOSPC` を発生させた。手動保存は `ABORTED`（HTTP 503）としてステージング残骸ゼロで中断し、既存の確定チェックポイントが無傷で、容量解放後に復元・再保存とも HTTP 200 で成功することを確認した。
3. **全境界障害ケース（10 ケース全合格）**：
   - `B1`：短い書き込み（short write）即時検出（HTTP 503）・既存保存の完全保全
   - `B2`：ファイル `fsync` `EIO` 時の手動保存 503 中断、および後方シーク再通過時の `auto` / `scripted` 失敗隔離（既存の確定 `auto/00000200` を先行削除せず無傷で保全）
   - `B3`：`rename` 前のステージングディレクトリ `fsync` `EIO`（ディレクトリ `fsync` 失敗の `suppress` 廃止確認、HTTP 503）
   - `B4a`：`rename` 自体の `EIO` 失敗（`ABORTED` → HTTP 503、ステージング残骸ゼロ、ランナー健全維持）
   - `B4b`：**`rename` 成立後の親ディレクトリ `fsync` `EIO`（`INDETERMINATE` → HTTP 409）**：保存成功（200）を返さず、`checkpoint_saved` を記録せず、`GET /api/checkpoints`・`status.checkpoints`・`list_checkpoints` に未確定保存を公開せず、ランナーが `PERSISTENCE_INDETERMINATE` フェイルクローズ停止状態（以後の全変更 POST 409）へ遷移することを確認
   - `B5a`：後方 `seek` 時の発番一時ファイル書込 `ENOSPC`（`ABORTED` → HTTP 503）：セッション位置 `head`・タイムライン・メモリ上の `rev` が一切変更されないことを確認
   - `B5b`：発番 `os.replace` 成立後の `state/` ディレクトリ `fsync` `EIO` → `PERSISTENCE_INDETERMINATE`（HTTP 409）停止ラッチ
   - `B6`：破損封印鍵（16 バイト）置換時の一時鍵書込 `ENOSPC` で元の破損鍵ファイルが消失・移動されないことを確認
   - `B7`：保存成功通知境界での実サブプロセス `SIGKILL` と残留 `.staging-*` からの別プロセス健全復旧・復元（HTTP 200）
   - `B8`：未使用領域での初回 `rev 0` 公開前中断時に `.revision-initialized` がロールバックされ `FRESH` が維持されることを確認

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
| バックエンド試験 | 既存全 110 件維持 | **全 120 件合格**（既存 MVP 110 件＋新規 Control-P1 10 件） | `pytest backend/tests` |
| フロントエンド試験・ビルド | 既存全 7 件維持 | **全 7 件合格**・本番ビルド成功 | `npm --prefix frontend test -- --run` |
| 状態遷移不変条件 | I-1〜I-8 維持＋I-9〜I-15 追加 | **I-1〜I-15 全成立** | [`docs/state_transition_model.md`](../../state_transition_model.md) |
| 固定 wheel ピン | SHA-256 不変 | `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（`VERIFIED`） | [`deploy/nsad_pin.json`](../../../deploy/nsad_pin.json) |

> **実 `Optimized` 経路に関する引き継ぎ事項**：本開発 VM は Intel Xeon 環境であるため、NSAD の実行経路判定仕様に基づき `Standard` 経路での検証を実施した。実 `Optimized` 適格 CPU（AMD EPYC 等）における `Standard`／実 `Optimized` 両経路の独立確認は Codex 独立 QA 環境へ引き継ぐ。

---

## 5. Codex 独立 QA 向け再実行手順

```bash
# 1. セットアップとフロントエンド検証
NSAD_CONTROL_DEV=1 scripts/setup.sh
npm --prefix frontend test -- --run
npm --prefix frontend run build

# 2. 静的検査・依存整合・固定 wheel 由来確認
.venv/bin/pip check
.venv/bin/ruff check --config backend/pyproject.toml backend \
  scripts/cp1_fault_injection_harness.py scripts/cp1_concurrency_harness.py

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

加えて、既存の独立監査ハーネス（PR #2 `oracle.py` 92,445 比較、PR #4 `browser.cjs` 実 Chromium 7 シナリオ、PR #11 `stop.cjs` 停止画面検証 — `STORAGE_LOCKED` 競合敗退プロセスに対してもそのまま適用可能）を `Standard`／実 `Optimized` の両経路で実行できる。
