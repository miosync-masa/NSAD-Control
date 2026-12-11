# Control-P1.1 独立差分監査報告書（PR #20 `de811a4`）

**総合判定：GO**（独立実行範囲：`Standard` 演算経路・実 `ext4` `/dev/vda`・カーネル `tmpfs` 実 `ENOSPC`。実 `Optimized` 経路は本監査ホスト CPU が非適格のため未実行であり、フォールバックは合格に計上しない。物理電源断は未実施。）

| 項目 | 内容 |
|---|---|
| 監査対象 | [PR #20](https://github.com/miosync-masa/NSAD-Control/pull/20) ブランチ `fix/control-p1-1-residual-findings` HEAD `de811a4192c8b9db0f8009186dd2221f33f10d3f`（製品コミット `e4e64bb4752ee5a524336312ff00f2ede8c18c32`） |
| 差分基準 | `main` `6bd3a3f52739d72f617eeafafa5f40465130935c`（D-33 製品基準 `d609614a666305d7f912461951403375fcf63312`、MVP 凍結基準 `2f2470f9cd8113cdccaec636a54439d9c13c711f`） |
| 監査対象所見 | PR #19 独立受入監査で記録された残件 2 件：`D33-A02`（Minor：稼働中ビュー喪失時の耐久台帳上書き）および `D33-A03`（観察：初回発番の部分永続化による未使用領域 `MISSING` 停止） |
| 実装者／独立監査者 | Codex（開発） ／ Antigravity（独立差分監査） |
| 監査環境 | Linux 6.18.65、Intel(R) Xeon(R) CPU @ 2.30GHz（2 vCPU；実 `Optimized` 非適格）、Python 3.13.18、Node.js v22.23.5、Chromium（Headless Chrome for Testing `159.0.8154.6`）、実 `ext4`（`/dev/vda` → `/var/lib/disk-mounts`）、Linux mount namespace `tmpfs`（`unshare -Ur -m`） |
| NSAD 固定資産 | ソースコミット `cc892877e63a3080b7bddf575c0b965f155cbbb3`、固定 wheel SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（インストール済み 84 ファイル全一致を確認） |

[機械可読記録](evidence.json) · [独立監査スイート・再実行手順](../../../audit/control-p1-1/README.md) · [生出力 JSON](raw/)

---

## 1. 差分境界と凍結資産の監査

`6bd3a3f5..de811a41` の全差分を検査し、変更が Control-P1.1 の対象範囲に厳密に限定されていることを確認した。

| 区分 | 差分内容と検証結果 |
|---|---|
| 製品コード（3 ファイルのみ） | [`backend/nsad_control/checkpoints.py`](../../../backend/nsad_control/checkpoints.py)（+98/−34）、[`backend/nsad_control/runner.py`](../../../backend/nsad_control/runner.py)（+2/−1）、[`backend/nsad_control/session.py`](../../../backend/nsad_control/session.py)（+75/−38） |
| 仕様・設計文書 | [`docs/state_transition_model.md`](../../state_transition_model.md)（`I-16`・`I-17` 追加）、[`docs/control_p1_design.md`](../../control_p1_design.md)、[`docs/design_decisions.md`](../../design_decisions.md)（`D-35` 追加）、[`docs/api_contract.md`](../../api_contract.md) |
| 試験・開発プローブ | [`backend/tests/test_control_p11.py`](../../../backend/tests/test_control_p11.py)（新規 15 件）、[`scripts/control_p11_probe.py`](../../../scripts/control_p11_probe.py)（新規）。**既存 131 バックエンド試験・7 フロントエンド試験の削除・緩和は 0 行** |
| 凍結保護対象（差分ゼロ） | `deploy/nsad_pin.json`、固定 wheel、[`observer.py`](../../../backend/nsad_control/observer.py)、[`persistence.py`](../../../backend/nsad_control/persistence.py)、[`app.py`](../../../backend/nsad_control/app.py)、[`scenarios.py`](../../../backend/nsad_control/scenarios.py)、`frontend/`、`backend/pyproject.toml`、`requirements*.lock`、過去の全監査ディレクトリ（`audit/control-p1-d33/`・`audit/final-mvp/`・`docs/qa/independent-*`）すべて **0 diff** |

開発者報告（[`docs/qa/control-p1-1/report.md`](../control-p1-1/report.md)）では `real_ext4: not_run`（`overlayfs` および `tmpfs` のみ実行）と明記されていたため、本独立監査では**全プローブおよび非回帰ハーネスの作業領域・`TMPDIR` を `/dev/vda` 上の実 `ext4` に配置して独立実行**し、未検証ギャップを埋めた。

---

## 2. 所見解消の独立検証（実 `ext4`）

### 2.1 `D33-A02`（Minor）の解消と不変条件 `I-16`（公開ビューの一方向派生）

**設計・コード監査結果：**
- [`record_published_checkpoint`](../../../backend/nsad_control/checkpoints.py#L381-L384) は [`_catalog_for_update`](../../../backend/nsad_control/checkpoints.py#L327-L341) を通じて耐久台帳 `state/published-checkpoints.json` のみを追加元とし、公開ビュー `state/checkpoint-list.json` および `checkpoints/` ディレクトリ走査を一切入力に使わない。
- [`_write_published_checkpoint_ids`](../../../backend/nsad_control/checkpoints.py#L365-L379) は①耐久台帳の一時書込＋ファイル `fsync`＋原子的置換、②`state/` ディレクトリ `fsync` が完了した後にのみ、③公開ビュー `state/checkpoint-list.json` を原子的に置換する。これにより D-33 の公開バリア（`CP1-R02` 10 境界）を完全に維持したまま一方向派生を実現している。
- [`Runner.restore`](../../../backend/nsad_control/runner.py#L247-L261) は `Session.restore` の前に排他リース下で [`repair_checkpoint_view`](../../../backend/nsad_control/checkpoints.py#L386-L401) を呼び出し、欠損・破損・旧状態のビューを耐久台帳から再構築する。ビュー再構築中の I/O 失敗は `PersistenceAbortedError`（HTTP 503）に変換され、台帳と稼働セッションを変更しない。
- コールド起動時の [`reconcile_storage_durability`](../../../backend/nsad_control/checkpoints.py#L484-L534) が台帳未収載の保存ディレクトリを採用する条件は、確定名・`manifest.json` 構造・全必須メンバーのサイズと SHA-256・**既存の `state/checkpoint-seal.key` による HMAC 封印照合**・ファイルと親階層の `fsync` の全成立に限定されている。破損台帳、または台帳と封印鍵の同時欠損（確定名保存あり）は `STORAGE_IO_ERROR`（HTTP 409）でフェイルクローズ停止する。

**実 `ext4` 上の実証結果：**

1. **無変更の [`audit/control-p1-d33/probe_view.py`](../../../audit/control-p1-d33/probe_view.py) による修正前後比較（[`ext4-view-before-6bd3a3f.json`](raw/ext4-view-before-6bd3a3f.json) / [`ext4-view-after-de811a4.json`](raw/ext4-view-after-de811a4.json)）：**

| 検証項目 | 差分基準 `6bd3a3f`（実 `ext4`） | 候補 `de811a4`（実 `ext4`） |
|---|---|---|
| `V1`（停止中のビュー削除＋`STORAGE_LOCKED` 読取差分ゼロ＋次所有者回復） | 合格 | **合格** |
| `V2`（停止中の台帳削除＋`STORAGE_LOCKED` 読取差分ゼロ＋次所有者回復） | 合格 | **合格** |
| `V3` 稼働中ビュー削除後の既存保存 `A` 復元 HTTP | **400（不具合再現）** | **200（無再起動で復元・ビュー修復）** |
| `V3` 新規保存 `C` 後の耐久台帳 ID 数／公開ビュー ID 数 | **1 件／1 件（`A`・`B` 消失）** | **3 件／3 件（`A`・`B`・`C` 完全一致）** |

2. **独立敵対的プローブ [`probe_p11_independent.py`](../../../audit/control-p1-1/probe_p11_independent.py) `Suite A`（`A1`〜`A10`、実 `ext4`）：**
   - `A1`・`A2`：稼働中のビュー削除後に「`restore(A)` → `save(C)`」および「事前 `restore` なしで直接 `save(C)` → `restore(A, B, C)`」の双方向とも無再起動で `{A, B, C}` が台帳・ビュー・API 一覧ですべて一致し全件 HTTP 200 で復元可能。
   - `A3`：稼働中のビューに対する **7 種の破損注入**（0 バイト切り詰め、不正 JSON、旧部分集合 `[A]`、実体のない幽霊 ID 追加、重複 ID `[A, A]`、パストラバーサル `"../escape"`、壊れた symlink）× 2 順序（復元先行／保存先行）＝**全 14 ケース**で破損ビューを入力にせず台帳から正規ファイルへ修復し `{A, B, C}` を保持。
   - `A4`：稼働中にビューを削除した直後に台本保存点（行 360）をまたぐ `seek(410)` を実行し、既存手動保存と新規台本保存の双方が台帳・ビューに揃い HTTP 200 で復元できることを確認。
   - `A7`：公開ビューが `[A, B]` を保持していても、正本である `published-checkpoints.json` を稼働中に削除または破損させた場合は新規保存・復元とも **HTTP 503** で拒否し、ビューからの逆流合成を行わないことを確認。
   - `A8`：`repair_checkpoint_view` 中の `os.replace` に `EIO`・`ENOSPC` を注入し、HTTP 503 で拒否されつつ台帳のバイト列・`mtime_ns`・稼働セッション位置（`head=90`）が不変であり、障害解除後の再試行で HTTP 200 となることを確認。
   - `A9`：台帳と `state/` の `fsync` 完了後・`checkpoint-list.json` 置換前の境界に `EIO`・`ENOSPC`・`SIGKILL` を注入。`EIO`／`ENOSPC` では所有者が `PERSISTENCE_INDETERMINATE`（HTTP 409）で停止し、`STORAGE_LOCKED` 競合プロセスには `{A, B}` のみが見えディスク差分ゼロ。`SIGKILL` 後は次の健全所有者が `{A, B, C}` を公開し 3 件すべて HTTP 200 で復元。
   - `A10`：コールド起動での①破損台帳 `STORAGE_IO_ERROR`（409・一覧空・破損ファイル無変更）、②台帳欠損＋有効鍵での正規封印保存 `A` のみ採用と HMAC 不一致の偽造保存 `forged-unsealed-ckpt` の不採用（復元 400）、③台帳と封印鍵の同時欠損（保存ディレクトリあり）での `STORAGE_IO_ERROR`（409）停止、④ビュー欠損時の `STORAGE_LOCKED` 非所有プロセスの未確定台帳非参照（一覧空・ディスク差分ゼロ）をすべて確認。

---

### 2.2 `D33-A03`（観察）の解消と不変条件 `I-17`（3 段階初回発番）

**設計・コード監査結果：**
- [`RevisionCounter._persist`](../../../backend/nsad_control/session.py#L402-L460) は初回発番時に①準備用一時ファイル `.bootstrap-revision-*.tmp` の書込＋ファイル `fsync`＋`state/.revision-initialized` への原子的置換（内容 `_BOOTSTRAP_PENDING = b"initializing-control-p1.1\n"`）＋`state/` の `fsync`、②暫定 `state/revision.json` の一時書込＋ファイル `fsync`＋原子的置換＋`state/` の `fsync`、③同一標識の完了値 `_BOOTSTRAP_COMPLETE = b"initialized\n"` への原子的置換＋`state/` の `fsync` を順に完了するまで、メモリ上の `self.value`・セッション・HTTP 応答のいずれも公開しない。
- [`_storage_has_prior_activity`](../../../backend/nsad_control/session.py#L193-L198) と [`_refresh_from_disk`](../../../backend/nsad_control/session.py#L235-L330) は、標識が厳密に `_BOOTSTRAP_PENDING` の通常ファイルであり、かつ既知の保存・発番履歴と矛盾しない場合に限り `INITIALIZING`（`healthy=True, last_rev=None`）と判定し、暫定 `revision.json` が存在する場合は `self._provisional` を下限として保持する（`candidate = max(self.value + 1, self._provisional, int(min_rev))`）。
- 完了標識設置後（`b"initialized\n"`）の `revision.json` 消失、準備標識の半書き、および旧形式（Control-P1 D-33 以前）の 5 種の曖昧クラッシュ像は、リビジョン発行済み領域と情報理論的に区別できないため、従来どおり `MISSING`（HTTP 409・ディスク差分ゼロ）で安全停止する。

**実 `ext4` 上の実証結果：**

1. **無変更の [`audit/control-p1-d33/crash_model_audit.py`](../../../audit/control-p1-d33/crash_model_audit.py) による修正前後比較（[`ext4-crashmodel-before-6bd3a3f-Standard.json`](raw/ext4-crashmodel-before-6bd3a3f-Standard.json) / [`ext4-crashmodel-after-de811a4-Standard.json`](raw/ext4-crashmodel-after-de811a4-Standard.json)）：**

| 指標 | 差分基準 `6bd3a3f`（実 `ext4`） | 候補 `de811a4`（実 `ext4`） |
|---|---:|---:|
| 追跡システムコール操作数 | 310 | **322** |
| 評価クラッシュ像総数（`base` / `dev_reorder` / `writeback` / `torn` / `dir_subset`） | 1,595 | **1,653** |
| 厳格キー重複除去の健全性（`developer_key == strict_key`） | 23 ＝ 23（併合なし） | **24 ＝ 24（併合なし）** |
| 未コミット領域の停止像（`unhealthy_uncommitted`） | **5 像（`dir_subset` で `MISSING`）** | **0 像（全 5 バリアントで 0）** |
| 不変条件違反（`failures`） | 0 | **0** |

2. **開発者プローブ [`scripts/control_p11_probe.py`](../../../scripts/control_p11_probe.py) の実 `ext4` 無変更再実行（[`ext4-dev-control-p11-Standard.json`](raw/ext4-dev-control-p11-Standard.json)）：**
   - 初回発番システムコール境界 **50/50 合格**、公開途中 `SIGKILL`＋競合プロセス検証 **合格**、初回発番途中 `SIGKILL`＋競合プロセス検証 **合格**。

3. **独立敵対的プローブ [`probe_p11_independent.py`](../../../audit/control-p1-1/probe_p11_independent.py) `Suite B`（`B1`〜`B5`、実 `ext4`）：**
   - `B1`：独立 OS プロセス（`faultsrv.py`）上で初回発番の **6 境界**（準備標識置換前、準備標識後 `state/` `fsync`、暫定 `revision.json` 置換前［ディスク上に `.revision-*.tmp` 残存を確認］、暫定 `revision.json` 後 `state/` `fsync`、完了標識置換前、完了標識後最終 `state/` `fsync`）×（`EIO`・`ENOSPC`・`SIGKILL`）＝**全 18 ケース**を検証。`revision.json` 置換前の障害は HTTP 503 で中断し同一プロセス再試行で `rev 0` を発行、`SIGKILL` 後は `FRESH` または `INITIALIZING` で起動して残留一時ファイルを掃除し `rev 0` を発行。完了標識置換後・最終 `fsync` 前の障害では所有者が `PERSISTENCE_INDETERMINATE`（409）で停止し、次回起動は `HEALTHY`（`last_rev=0`）として **`rev 1`** に進み `0` を再使用しないことを確認。
   - `B2`：`INITIALIZING` 状態で暫定 `revision.json` に `{"last_rev": 5}` が記録されたクラッシュ像から起動し、`min_rev=0` の通常 `POST /api/session/start` を実行しても下限 `5` が維持され `rev 5` が払い出されることを確認。
   - `B3`：旧形式の曖昧 5 像（完了標識単独、0 バイト標識、半書き `"initia"`、標識なし `.revision-*.tmp` JSON、標識なし 0 バイト `.revision-*.tmp`）＋新形式準備標識の半書き（`"initializing-control-"`）＋外部ファイルを指す symlink 標識の **全 7 像**で `MISSING` 停止・全 9 変更 POST が HTTP 409・起動前後および操作試行後の**保存領域ディスク差分ゼロ**を確認。
   - `B4`：初回発番完了後、チェックポイントを **1 件も保存せずに** `rev 1` まで進めて停止し `state/revision.json` を削除した場合、残った完了標識により確実に `MISSING`（HTTP 409・ディスク差分ゼロ）で停止し、`INITIALIZING` と誤認しないことを確認。
   - `B5`：`_BOOTSTRAP_PENDING` 準備標識と 5 種の既存履歴（耐久台帳、公開ビュー、確定保存ディレクトリ、自動保存ディレクトリ、自動保存 `.prev-*` 退避ディレクトリ）を同時に配置した矛盾領域すべてで `CORRUPTED`（HTTP 409・ディスク差分ゼロ）となることを確認。

---

### 2.3 版間引き継ぎ互換性（`Suite C`：`6bd3a3f` → `de811a4`、実 `ext4`）

差分基準 `main`（`6bd3a3f`）のバックエンドプロセスを実 `ext4` 上で起動し、`checkpoint_restart` シナリオで行 360 の台本保存・行 200/400/600 の内部自動保存・行 700 の手動保存を作成して正常停止した後、同一保存領域に対して候補 `de811a4` を別プロセスで起動した（`Suite C`）：
- `HEALTHY`（`last_rev=0`）で起動し、既存の封印鍵 `state/checkpoint-seal.key` および既存チェックポイント全メンバーファイルの SHA-256 は **1 バイトも変更されない**。
- `6bd3a3f` が作成した台本保存（行 360 → `rev 1`）および手動保存（行 700 → `rev 2`）がともに HTTP 200 で復元でき、旧 `rev 0` を指定した速度変更は HTTP 409 で拒否され、旧カーソル `500` を持つ WebSocket クライアントは `keep_until=0`・`start=0` で先頭から完全再同期された。
- 復元後に候補 `de811a4` で行 720 へ進めて新規手動保存を追加すると、旧保存 2 件＋新保存 1 件の計 3 件が耐久台帳・公開ビュー・API 一覧すべてで一致した。

---

## 3. 不変条件（`I-1`〜`I-17`）の検証対応

| 不変条件 | 判定 | 本監査での主な根拠（実 `ext4`） |
|---|---|---|
| `I-1`〜`I-8`（MVP 観測位置・単調発番・疎な制御ログ・封印・状態機械整合） | **維持** | 状態機械走査 130 遷移失敗 0、バックエンド 146 試験、`Suite C` WebSocket 再同期・旧 rev 409 |
| `I-9`（Single Writer — ディレクトリ inode `flock` 単一所有者） | **維持** | `probe_r01.py` 4/4、`probe_rootmove.py` 4/4、並行排他ハーネス 7/7、`A9`・`A10d` |
| `I-10`（Durable Publication — 永続化確定後の公開） | **維持** | `probe_r02.py` 10/10、PR #15〜#17 固定プローブ 9/9、`A8`・`A9` |
| `I-11`（Revision Uniqueness — クラッシュ・並行起動をまたぐ発番一意性） | **維持** | `crash_model_audit.py` 1,653 像違反 0、`B1` 全 18 ケース、`B2` 下限単調性 |
| `I-12`（Checkpoint Integrity — クラッシュ収束を含む完全性） | **維持** | `A10b` 未封印偽造保存の不採用、障害注入ハーネス 15/15、状態機械走査 |
| `I-13`（Failure Isolation — 永続化障害の既存保存隔離） | **維持** | `A7`・`A8` 503 時の台帳・稼働セッション無変更、カーネル `tmpfs` 実 `ENOSPC` |
| `I-14`（Fail Closed — 不信・不確定・非所有時の安全停止と差分ゼロ） | **維持** | `B3` 7 像・`B4`・`B5` 5 像・`A10`・Chromium 停止画面 2 種すべて全 POST 409・差分ゼロ |
| `I-15`（Recovery Consistency — 復旧後の全体整合） | **維持** | `probe_view.py` `V1`〜`V3`、`probe_r03.py`、`Suite C` 版間復元 |
| `I-16`（公開ビューの一方向派生 — `D33-A02` 対応） | **成立** | `probe_view.py` `V3`（400→200、1件→3件）、独立 `Suite A` `A1`〜`A10` 全合格 |
| `I-17`（初回発番の一意性と再開 — `D33-A03` 対応） | **成立** | `crash_model_audit.py`（停止像 5→0）、開発者 50 境界、独立 `Suite B` `B1`〜`B5` 全合格 |

---

## 4. Control-P1・MVP 全体の非回帰検証（`Standard` ＋ 実 `ext4`）

| 検証スイート | 実行結果 | 証跡 |
|---|---|---|
| バックエンド単体・統合試験（`pytest`） | **146 passed**（既存 131 ＋ 新規 `test_control_p11.py` 15） | CI ＋ ローカル実測 |
| 静的解析・依存整合（`ruff check` / `pip check`） | **エラー 0 件**／不整合なし | `backend/`・`audit/control-p1-1/` |
| フロントエンド単体試験・本番ビルド | **7/7 合格**・`tsc --noEmit && vite build` 成功 | Vitest / Vite 8.4.2 |
| D-33 独立プローブ（`R01` / `R02` / `R03` / `rootmove`） | **4/4**、**10/10**、**意味論同一**、**4/4（`D33-A01` 維持）** | [`ext4-r01`](raw/ext4-r01-Standard.json), [`ext4-r02`](raw/ext4-r02-Standard.json), [`ext4-r03`](raw/ext4-r03-Standard.json), [`ext4-rootmove`](raw/ext4-rootmove-Standard.json) |
| PR #15・#16・#17 固定プローブ（無変更） | **3/3**、**3/3**、**3/3**（計 **9/9 合格**） | [`ext4-pr15`](raw/ext4-pr15-Standard.json), [`ext4-pr16`](raw/ext4-pr16-Standard.json), [`ext4-pr17`](raw/ext4-pr17-Standard.json) |
| Control-P1 障害注入ハーネス（実 `ext4` ＋ `tmpfs` 実 `ENOSPC`） | **15/15 合格**、揮発モデル違反 0、カーネル `tmpfs` `ENOSPC` HTTP 503 回復 | [`ext4-cp1-fault-Standard.json`](raw/ext4-cp1-fault-Standard.json) |
| Control-P1 プロセス間排他ハーネス（実 `ext4`） | **7/7 合格** | [`ext4-cp1-conc-Standard.json`](raw/ext4-cp1-conc-Standard.json) |
| 状態機械走査（[`qa2_state_machine_scan.py`](../../../scripts/qa2_state_machine_scan.py)） | **130 遷移・失敗 0** | [`ext4-state-Standard.json`](raw/ext4-state-Standard.json) |
| 公開スナップショット並行一貫性（[`concurrent_publication.py`](../../../audit/final-mvp/concurrent_publication.py)） | **2/2 合格**（`head 330` 境界維持） | [`ext4-concurrent-Standard.json`](raw/ext4-concurrent-Standard.json) |
| 独立数値オラクル（PR #2 `oracle.py` ＋ PR #4 `matrix.py`） | **7 シナリオ・92,445 比較・不一致 0**・Stage 2 遡及 6 行一致 | [`ext4-matrix-Standard.json`](raw/ext4-matrix-Standard.json) |
| 実 Chromium UI E2E（PR #4 `browser.cjs`） | **7/7 シナリオ WebSocket＝REST 一致**・JS エラー 0・Stage 2 6 行一致 | [`ext4-browser-Standard.json`](raw/ext4-browser-Standard.json) |
| 実 Chromium 停止画面（`MISSING`・`STORAGE_LOCKED`） | 双方とも全操作ボタン無効・POST 送信 0 件・**ブラウザ操作前後ディスク差分ゼロ** | [`ext4-stop-missing-Standard.json`](raw/ext4-stop-missing-Standard.json), [`ext4-stop-locked-Standard.json`](raw/ext4-stop-locked-Standard.json) |

---

## 5. 新規所見および観察事項

- **Critical / Major / Minor：0 件**
- **観察事項（電源断・協調プロセス障害モデル外の挙動記録）：2 件**

| ID | 区分 | 内容と評価 |
|---|---|---|
| `P11-O1` | 観察 | 稼働中に外部プロセスが `state/checkpoint-list.json` を直接削除した直後、保存や復元を伴わない `POST /api/session/seek`（例：行 40）または `POST /api/session/start` を先に実行すると、`Runner._refresh_checkpoints()` がビューを再読込するため `GET /api/checkpoints` が一時的に `[]` を返す（`Suite A` `A5` で実測確認）。ただし正本の耐久台帳 `state/published-checkpoints.json` は無傷で保持されており、ID 指定の `POST /api/checkpoints/{id}/restore`（HTTP 200）、次回保存（手動・台本）、または再起動によって即座に全件再構築される。[`docs/api_contract.md`](../../api_contract.md) の仕様記述（「次回保存時に再構築する。復元の前にも健全な所有者が必要に応じて再構築する」）と一致しており、データ損失も不変条件違反も生じない。 |
| `P11-O2` | 観察 | 外部プロセスが `state/checkpoint-list.json` を削除して同名の**ディレクトリ**を作成した場合、POSIX `os.replace` が `IsADirectoryError`（`EISDIR`）を送出するため、復元は HTTP 503、再起動時は `STORAGE_IO_ERROR`（HTTP 409）でフェイルクローズ停止し、耐久台帳 `state/published-checkpoints.json` の既存 ID は一切失われない（`Suite A` `A6` で実測確認）。内部状態ファイルのディレクトリ置換は電源断や製品動作では発生せず、安全側に停止するため問題ない。 |

---

## 6. 開発者提出 `Optimized` 証跡の精査と未検証事項（保証境界）

1. **実 `Optimized` 経路の扱い：**
   - 本監査ホスト（Intel Xeon @ 2.30GHz）では `NSAD_GATE1_PATH=Optimized` 指定時に `Standard` へフォールバックすることを `route_check.py` で確認した。監査規約に従い、フォールバック実行は `Optimized` 合格として一切計上せず、本監査としての実 `Optimized` 独立実行は **未実行** とする。
   - 別途、開発者が提出した適格機（AMD EPYC 9V74）上の生ログ [`release-probe-Optimized.json`](../control-p1-1/raw/release-probe-Optimized.json) および [`crash-Optimized.json`](../control-p1-1/raw/crash-Optimized.json) を精査し、`execution_paths` が `{"core": "Optimized", "phase2": "Optimized"}` と記録されていること、50/50 境界合格、および 1,653 クラッシュ像で `unhealthy_uncommitted: 0`・`failures: 0` であることの内部整合を確認した。
2. **ストレージ・電源断の保証境界：**
   - 本監査で独立に実証したのは、**実 `ext4`（`/dev/vda`）およびカーネル `tmpfs` 上での実プロセス `SIGKILL`・システムコール層 `EIO`／`ENOSPC` 注入・実容量枯渇・揮発書き込み消失モデル（1,653 像）** における契約成立である。
   - 物理電源断、デバイスの揮発ライトキャッシュによる `fsync` 完了偽装、`ext4`／`tmpfs` 以外のファイルシステム（XFS、Btrfs、NFS 等）、および `dm-flakey` 等のブロックデバイス層 I/O 障害は未検証であり、実機配備環境での物理電源断耐久性を本監査単独で保証するものではない。

以上の独立差分検証および全非回帰検証の結果に基づき、Control-P1.1（PR #20 `de811a4`）を **GO** と判定する。なお、本監査ブランチは監査資料および独立監査プローブのみを追加し、製品コード・既存試験・NSAD 固定資産には一切変更を加えていない。
