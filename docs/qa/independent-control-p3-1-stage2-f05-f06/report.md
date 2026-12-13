# Control-P3.1 Stage 2 — F05/F06 独立閉鎖監査報告書（PR #24 / `dadbbd0`）

## 0. 総合判定・監査対象・環境

| 項目 | 内容 |
|---|---|
| 監査 ID | `independent-control-p3-1-stage2-f05-f06-20261212` |
| 監査担当 | Carbon（独立 QA） |
| 対象リポジトリ / PR | `miosync-masa/NSAD-Control` — Draft PR #24 (`design/control-p3-1-bounded-history`) |
| 前回独立監査 PR | PR #26（`8f5822c` 監査、判定 `NO-GO`）、PR #27（`aa53c50` 監査、判定 `NO-GO`） |
| 基準 `main` | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 初回 Stage 2 HEAD | `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`（製品コミット `b5a3cc2`） |
| 修正前監査対象 HEAD | `aa53c505c4c86dbde49af10c3750b16989845c45`（閉鎖コミット `480f8e9`） |
| 修正後監査対象 HEAD | `dadbbd05fa25ed12c2b0c5e7d615185c695f29de` (`dadbbd0`) |
| 固定 NSAD ソース / wheel SHA-256 | `cc892877e63a3080b7bddf575c0b965f155cbbb3` / `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（84/84 ファイル一致） |
| **総合判定（Stage 2 最終閉鎖・Stage 3 移行可否）** | **`NO-GO`**（集計器終了コード **`1`** — `CP3-S2-F01`〜`F06` 全 6 件は閉鎖完了、新規 Major 所見 **`CP3-S2-F07`** `1` 件；※P3.1 全体の最終承認とは区別する） |
| 必須監査ゲート集計 | 全 `40` ゲート（前回 `36` + 新規 `4`）中 **`39` 合格 / `1` 失敗**（`s2f.f05_post_stop_latched_and_unpolled_admission`） |
| 旧所見 `F01`〜`F06` 閉鎖状態 | `CP3-S2-F01`: **CLOSED** / `F02`: **CLOSED** / `F03`: **CLOSED** / `F04`: **CLOSED** / `F05`: **CLOSED** / `F06`: **CLOSED** |
| 新規所見内訳 | Critical `0` 件 / **Major `1` 件（`CP3-S2-F07`）** / Minor `0` 件 |
| 製品コード・固定 wheel・既存試験の変更 | **ゼロ**（監査成果物は独立ブランチ・別 PR に分離、PR #24 未マージ、Stage 3 未着手） |

### 監査環境と実行経路の分離

- **OS / カーネル / Python**: `Linux-6.18.65-x86_64-with-glibc2.39`（Ubuntu 24.04）、Python `3.13.18`（`numpy 2.5.5`, `scipy 1.18.1`, `scikit-learn 1.9.1`, `numba 0.68.1`, `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`）。
- **検証ファイルシステム**:
  - **実 `ext4`**（`/dev/vda` 上の独立作業領域）で耐久性・`fsync`・`SIGKILL`・全 34,334 行オラクル・交互 3 走メモリ/局所性能試験を実施。
  - **実 Linux カーネル容量制限 `tmpfs`**（`unshare -Ur -m` による `size=1024k` / `size=1536k` 実マウント）で、開発者提出資料（`docs/qa/control-p3-1/stage2-f05-f06.md` §3）で環境制約により未実行と報告されていた実 `ext4` / 実カーネル `ENOSPC` 試験（`CP3-S2-A02` および `F03` 全ケース）を独立完走・合格確認した。
- **CPU / NSAD 実行経路**: `Intel(R) Xeon(R) CPU @ 2.30GHz`（2 vCPU）。`Standard` 経路は `VERIFIED`。`Optimized` 指定時は固定 wheel が `execution_info["path"] == "Standard"`（`"reason": "unverified environment"`）へフォールバックするため、**Standard フォールバックを Optimized 合格に算入せず、`実Optimized` は「未検証（非適格ホスト）」として厳格に分離**した。

### PR #26・PR #27 未変更プローブ・集計器（全 12 ファイル）の同一性確認

PR #26（`8184c51`）および PR #27（`a195825`）の独立プローブ・集計器・自己検証試験・過去の全生証拠を 1 バイトも変更・削除せず保持し、`docs/qa/independent-control-p3-1-stage2-f05-f06/raw/static_and_tests.json` で全 12 ファイルの SHA-256 完全一致を検証した。

| 出典 PR | 保全ファイル | SHA-256（過去監査コミットと完全一致） | `dadbbd0` 再評価 |
|---|---|---|---|
| PR #26 | `probe_a01_canonical_and_index.py` | `39d7ff8ecd66db105b183785522bff80c407be6c4f6dfeeeb2ec3bffd1e2ee90` | **PASS** (6/6) |
| PR #26 | `probe_a02_durability_and_ownership.py` | `7a832244cacdf824cfc202d83c13d6effd78ead31ae30ba2c2b1a1366a56a2ce` | **PASS** (5/5, 実 `ext4` + 実 `tmpfs`) |
| PR #26 | `probe_a03_generations_and_transitions.py` | `3235b9a1cbcd99d559264195e178d3c1dd86448857f4d4d6139e228162474bec` | **PASS** (4/4) |
| PR #26 | `probe_a04_wheel_equivalence.py` | `09ee30ad62f7074a3528b1f443274ec253a9f20ecbc46ac714584ae2d8c7b379` | **PASS** (34,334 件・171,682 比較・不一致 0) |
| PR #26 | `probe_a05_memory_and_perf.py` | `9cc9e04ccb12ed70bc74033f849219ed87a4b6e52d082294217fa170b1653036` | **PASS** (交互 3 走 + 複数規模 + WS MAX) |
| PR #26 | `probe_a06_concurrency_and_leaks.py` | `7c7f52e20d6ae1987dda9895e6f28aa17d24259dcce17f46d5c0189b38676b0e` | **PASS** (5/5) |
| PR #27 | `probe_closure_f01_f04.py` | `da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43` | **PASS** (**5/5** — 旧 `F05` 反例含む全件合格) |
| PR #27 | `probe_closure_a06_investigation.py` | `d8d8dcab12e72b3859c7d47c2bc7fd5a7e90920a5d4d0b401bc83b7f3308e074` | 保全・継承（`probe_a06_recheck.py` で再検証） |
| PR #27 | `probe_closure_hmac_perf.py` | `6c30d35bed50565ab550f91bdc60b1d5c330b6ee4988fd279299333754e8a963` | 保全・継承（`probe_local_perf.py` で再検証） |
| PR #27 | `probe_static_closure.py` | `613907977b6fe194a78d0b070f9f090b50e90c5bc349d652a586bd81fb9a3468` | 保全 |
| PR #27 | `summarize.py` | `1d7ea5ea4ae9ee423722d332b85437cce01bbda40c99293bd96e55fee7c23115` | 保全（61 自己検証試験 PASS 維持） |
| PR #27 | `test_closure_summarizer.py` | `40cd460cb3adc0e1e47085b593aac282944afe70839bd36b8098d549817b56d8` | **PASS** (61/61) |

---

## 1. F01〜F06 の閉鎖状態と F05 Admission・Projection 独立閉鎖監査

### 1.1 F01〜F06 閉鎖状態サマリ

| 所見 ID | 出典 | 概要 | `dadbbd0` 閉鎖判定 | 検証根拠 |
|---|---|---|---|---|
| `CP3-S2-F01` | PR #26 Major | 異種別有効セグメント行への SQLite `offsets` 置換による偽造行公開・保存 | **CLOSED** | `closure_f01_f04.json` (`f01_expanded_closure_matrix`: 10/10 変異 PASS) |
| `CP3-S2-F02` | PR #26 Major | 派生 SQLite `clocks` 改変の正本 JSONL 逆流・不正チェックポイント公開 | **CLOSED** | `closure_f01_f04.json` (`f02_expanded_closure_matrix`: 8/8 変異 + 再構築一致 PASS) |
| `CP3-S2-F03` | PR #26 Major | 初回 `HEAD` 確定前 `ABORTED` による孤立世代残存と既存保存復元阻害 | **CLOSED** | `closure_f01_f04.json` (`f03_expanded_closure_matrix`: 実 `ext4` EIO 4 境界 + 実 `tmpfs` ENOSPC + SIGKILL 5 境界 PASS) |
| `CP3-S2-F04` | PR #26 Minor | 後続書込障害時の確定済み既存 pin 途中切断 | **CLOSED** | 書込障害後も確定済み `128/128` 行完走・`G0`/`G1` 世代横断維持を確認 |
| `CP3-S2-F05` | PR #27 Major | `Clock` 索引破損時の既存 pin 継続と `PERSISTENCE_INDETERMINATE` 保存停止後の新規 HTTP/EXPORT 受理 | **CLOSED** | 原反例 `99 行 -> 0 行`・`HTTP 200 -> 409` 反転、全経路 pin 失効・`Admission`/`Projection` 分離確認（ただし未ポーリング境界に新規 `CP3-S2-F07` あり） |
| `CP3-S2-F06` | PR #27 Minor | 共有 SQLite 接続上の `Clock` ロック非対称性 | **CLOSED** | `closure_f06_lock_contract.json`（共通 `threading.RLock`・128 件ページ照合・`yield` 中非保持・`auto` SQL `0` 件 `O(1)` 全 4 ケース PASS） |

### 1.2 PR #27 未変更 F05 反例の修正前後対照（`s2f.unmodified_pr27_f05_before_vs_after`: PASS）

PR #27 の `probe_closure_f01_f04.py`（SHA-256 `da6702a2...`、バイト変更なし）を、修正前 `aa53c50`（分離 worktree）と修正後 `dadbbd0` に対して同一実 `ext4` 上で実行した対照結果（生証拠：`docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_f05_admission_projection.json`）：

| PR #27 未変更反例項目 | 修正前 `aa53c50`（失敗対照） | 修正後 `dadbbd0`（成功対照） |
|---|---|---|
| `Clock.coordinate` 破損検出後の既存 pin 残余返却行数 | `99` 行完走（`existing_pin_stopped=False`） | **`0` 行（即時 `RevisionStateError` で中断）** |
| `Clock.state` 破損検出（手動保存）後の既存 pin 残余返却行数 | `99` 行完走（`existing_pin_stopped=False`） | **`0` 行（即時中断）** |
| `Clock.state` 破損停止後の新規 `GET /api/session/records` / `EXPORT` | `HTTP 200` / `HTTP 200` | **`HTTP 409` / `HTTP 409`** |
| 手動保存 `PERSISTENCE_INDETERMINATE` 停止後の新規 `GET /api/session/records` / `EXPORT` | `HTTP 200` / `HTTP 200` | **`HTTP 409` / `HTTP 409`** |
| 純粋な後続書込障害（`History._write` `ENOSPC`）時の既存 pin | `128/128` 行完走、新規 pin は `HTTP 409` | **`128/128` 行完走維持、新規 pin は `HTTP 409`** |

### 1.3 Admission・Projection 停止管理の重点監査結果（`s2f.f05_clock_revocation_separation_atomicity_and_generations`: PASS）

1. **`Clock.state` / `Clock.coordinate` / SQLite 破損検出後の全経路既存 pin 中断**:
   - `Clock.state()` 改ざん・`Clock.coordinate()` 改ざん・`DROP TABLE clocks` の全 3 条件において、直接 `records.snapshot()`・`control.snapshot()`・`History.events()`、1 チャンク送信後に宙吊り待機中の ASGI HTTP/EXPORT ストリーム（`/api/session/records`, `/api/export/records.jsonl`, `/api/export/events.jsonl`）、および接続中の WebSocket `/ws`（close code `1011`）がすべて直ちに失効し、失効後の `runner.readers == 0` への完全解放を確認した。
2. **全世代共有 `Admission` と世代別 `Projection` の責務分離・旧世代 pin 隔離**:
   - 後方シークにより旧世代 `G0` と現行世代 `G1` が並存する状態で、`G1` 側の `clocks` を破損させて `G1.index.projection.invalidate()` を発火させても、全世代 `Admission` は新規入場を閉鎖する一方、**`G0` 上で進行中の健全な既存 pin は `G1` 破損の影響を受けず確定済み残行を完走**することを確認した。
   - 逆に `G0` 側で破損が検出された場合も、共有 `Admission` が閉じて `G1` の新規 pin は拒否されつつ、**既に開始済みの健全な `G1` pin は完走**することを確認した。
3. **複数停止理由の単調蓄積と書込停止後の追加破損による生存 pin 失効**:
   - 先に純粋な書込失敗（`STORAGE_IO_ERROR`, `read_failed=False`）が発生した時点では既存 pin は継続読出し可能（`next(pin)` 成功）であり、その停止状態のまま `Clock.coordinate` 破損が追加検出されると `Projection.damage` が単調にラッチ（`read_failed=True`）され、生存していた既存 pin が次行で直ちに失効することを確認した。
4. **停止判定と pin 受付の原子性・traceback 非保持**:
   - `Log.snapshot()` が `with self.history.index.lock:` 内で `admission.require_open()` と `frontier` 取得を単一線形化点として実行するため、`threading.Barrier(2)` による `stop` 対 `snapshot` 競合（40 反復）で不整合状態は `0` 件であり、`Admission.stop()` が `exc.with_traceback(None)` を格納するため例外送出フレームの局所オブジェクトが `weakref` + `gc.collect()` で確実に回収されることを確認した。
5. **未確定 RAM 時計座標（`Clock.locate`）の非迂回性**:
   - コミット前に `Clock.pending`（RAM）に入った座標は破損検出前の `Clock.locate()` 診断参照のみ可能であり、停止後は `Clock.coordinate()`・`Clock.state()`・`History.commit()`・`POST /api/checkpoints` のいずれも `RevisionStateError` / `HTTP 409` で拒否され、確定・保存・公開の迂回経路にならないことを確認した。
6. **所有権喪失後の書込禁止と診断・状態照会の維持**:
   - 保存領域ルート移動（`OWNERSHIP_LOST`）後、旧パスへの新規ファイル生成は `0` 件・移動先ディレクトリツリー全体のファイル/サイズ/SHA-256 差分も `0` 件であり、かつ停止状態でも `/api/health` (`200`)・`/api/system` (`200`)・`/api/session` (`200`, `revision_state` / `history_access` 診断)・`/api/checkpoints` (`200`)・セッション未開始時の診断用 `/ws` (`hello` + `status`) が維持されることを確認した。

---

### 1.4 新規検出所見 `CP3-S2-F07`（Major — Stage 2 最終閉鎖ブロッカー）

`s2f.f05_post_stop_latched_and_unpolled_admission` において、**事前に `GET /api/session` をポーリングしていない実 TCP クライアント**に対して、開発者の許可行列（`docs/qa/control-p3-1/stage2-f05-f06.md` §1：発番不信・所有権喪失とも `新pin / HTTP / EXPORT / WS / 内部` すべて `×`）を検証した結果、以下の残存 Major 所見 **`CP3-S2-F07`** を検出した。

| 項目 | 内容 |
|---|---|
| **Finding ID** | `CP3-S2-F07` |
| **致命度** | **Major** |
| **対応する不変条件** | `I-3`（Fail-Closed Revision Trust）、`I-9`（Single Writer / Ownership Lease）、`I-14`（Fail Closed）、`I-20`（Generation Pinning & Bounded Concurrent Read）、`I-22`（Fail-Closed Index & Persistence Boundary） |
| **対象ファイル・行** | `backend/nsad_control/runner.py:191-196, 215-227`、`backend/nsad_control/app.py:197-205, 214-230, 247-257, 290-305`、`backend/nsad_control/history.py:339-350, 655-658` |
| **再現手順** | `PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_f05_admission_and_projection.py --work-dir /tmp/closure_f05 --pre-worktree <aa53c50_worktree> --output /tmp/f05.json`（ケース `post_stop_refusal_latched_and_unpolled_disk_transitions`） |
| **期待値** | `docs/qa/control-p3-1/stage2-f05-f06.md` §1 の許可行列（「発番不信」「所有権喪失」とも `新pin`・`HTTP`・`EXPORT`・`WS`・`内部` すべて `×`）および §3（「HTTP 409 はヘッダー前に限り…WS の新規入場は 1013」）に従い、クライアントが直前に `GET /api/session` を呼んでいない場合であっても：<br>1. `state/revision.json` の欠損・破損・巻戻り（発番不信）発生後は、新規 `GET /api/session/records`・`/api/session/control-log`・`/api/export/records.jsonl`・`/api/export/events.jsonl` がすべて `HTTP 409`、新規 `WS /ws` が `accept` 前 `1013`、内部 `session.records[0]` が `RevisionStateError` で拒否される。<br>2. 保存領域移動・置換（所有権喪失）発生後も、新規 HTTP/EXPORT 4 経路がヘッダー送信前に `HTTP 409`（停止ステータス `OWNERSHIP_LOST`、かつ正本/索引破損ではないため `history_access.read_fault == None`）で拒否され、内部キャッシュ読出しも拒否される。 |
| **実測値** | 1. **発番不信（`revision_unlinked` / `revision_corrupted` / `revision_rolled_back`）で事前に `GET /api/session` を呼ばない場合**:<br>・実 TCP Uvicorn 上で新規 HTTP/EXPORT **全 4 経路すべてが `HTTP 200 OK` で全件ペイロード（`records`: `33,630〜33,634 B`、`control-log`: `616 B`、`export/records.jsonl`: `33,525〜33,529 B`、`export/events.jsonl`: `539 B`）を完走返却**した。<br>・内部 `session.records[0]`（32 バッチ RAM キャッシュヒット）も例外を送出せず成功した。<br>・新規 `WS /ws` も `1013` で入場拒否されず、**接続を `accept` して `"hello"` フレームを送信した後にステータス構築時の例外で `1011` 切断**となった。<br>2. **所有権喪失（`ownership_moved_records_first` / `ownership_moved_export_first`）で事前に `GET /api/session` を呼ばない場合**:<br>・初回の `GET /api/session/records`（または `GET /api/export/records.jsonl`）がヘッダー前 `409` にならず **`HTTP 200 OK` ヘッダーと部分本文（`99 B` / `0 B`）を送信した後にストリーム途中で切断**した。<br>・さらに途中失敗した `History._iterate()`（`history.py:655-658`）が `StorageOwnershipError("OWNERSHIP_LOST", ...)` を `RevisionStateError("STORAGE_IO_ERROR", "history read refused: ...")` に書き換えて `self.index.projection.invalidate(fault)` を呼ぶため、**停止理由が `OWNERSHIP_LOST` ではなく `STORAGE_IO_ERROR` に誤分類され、正本・索引が一切破損していないにもかかわらず `history_access.read_fault` に偽の読取り破損がラッチ**された。<br>・内部 `session.records[0]`（RAM キャッシュヒット）も拒否されず成功した（なお旧パス・移動先へのディスク書込自体は `0` 件を維持）。 |
| **根本原因と既存試験が見逃した理由** | 1. **発番不信**: `Runner.require_history()`（`runner.py:191-196`）がディスク上の発番記録を再検査する `self.revisions.require_healthy()` ではなく、既にラッチ済みのメモリ状態しか見ない `self.revisions.admission.require_open()` のみを呼んでいる。<br>2. **所有権喪失**: `session_records`（`app.py:216`）・`session_control_log`（`app.py:225`）・`_snapshot`（`app.py:248`）はいずれも **`async with runner.lock:` を取得した内側で `readable()` -> `runner.require_history()` -> `runner._sync_lease_health()` を呼ぶ**が、`_sync_lease_health()`（`runner.py:216`）に `if self.lease.owned and self.lease.persistence_healthy and not self.lock.locked():` という条件があるため、**HTTP/EXPORT 読出し入場時には `self.lock.locked() == True` となって `self.lease.verify_still_valid(self.storage)` が 100% スキップされる**。<br>3. **開発者試験（`backend/tests/test_stage2_admission.py:74-86`）が見逃した理由**: 75〜77 行で `revision.json` 削除および `root.rename(...)` を行った直後の **78 行で `before = api.get("/api/session").json()` を先に実行**していた。`/api/session` は `runner.lock` の外側で `revisions.describe()`（`_refresh_from_disk()`）と `_sync_lease_health()`（`lock.locked() == False`）を実行するため、85〜94 行の HTTP/EXPORT/WS/内部試験に到達する前に `Admission` が事前ラッチされていた。 |
| **修正の必要性** | **必須（Major）** — Section 1 要件「停止後の新規 HTTP、EXPORT、WS、内部 snapshot 拒否」および開発者自身の許可行列（`stage2-f05-f06.md` §1）に直接違反し、所有権喪失時に偽の `STORAGE_IO_ERROR` / `read_fault` を誤記録する。 |
| **Stage 3 への影響** | Stage 3 の `/api/v2` カーソルページング読出しクライアントや EXPORT クライアントは、各読出し要求の前に毎回 `GET /api/session` をポーリングしないため、`require_history()` および内部読出しゲート単独で発番健全性と所有リース検証を完結させる必要がある。 |

---

## 2. F06 ロック契約の独立検証（`s2f.f06_shared_rlock_paged_scan_and_zero_sql_auto`: PASS — `CP3-S2-F06` CLOSED）

共有 SQLite 接続（`Index.db`）と時計状態の共通 `threading.RLock`（`Admission.lock is Projection.lock is Index.lock`）について、全 9 観点を独立検証し、すべて合格を確認した（生証拠：`docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_f06_lock_contract.json`）。

1. **再入安全性**: `Clock.locate -> Clock.coordinate`、`Clock.state -> len(Clock)`、および `with h.index.lock:` 内からのネスト呼び出しにおいて、正常系・例外送出系（範囲外 `IndexError` / 改ざん `RevisionStateError`）とも別スレッドからロック解放が確認された。
2. **`Runner.lock`（非同期）とのロック順序・デッドロック/飢餓検証**: `app.py` / `runner.py` の全経路が `async with runner.lock -> sync Index.lock (RLock)` の一方向順序を守り、`RLock` 保持中に `runner.lock` を待つ逆順序が存在しないことを確認。並行読出し・追記・時計照合の 4 スレッド負荷で `691` 回の整合観測すべてエラー `0` 件・デッドロック `0` 件（`RLock` 待機 `p99 = 1.817 ms`, `max = 3.217 ms`）。
3. **時計件数・累積指紋・未確定分の原子的一貫性**: 並行追記中も `len(clock)`（確定 + `pending`）、`clock_count`、累積 `clock_hash`、および `pending` 末尾座標に中間不整合が露出しなかった。
4. **128 件ページによる `Clock.state()` 累積照合の完全性とページ間競合**:
   - 境界件数 `0, 1, 127, 128, 129, 255, 256, 257, 513` の全 9 サイズで累積 SHA-256 の完全一致を確認。
   - 負の `idx=-1`・末尾余剰行・ページ境界欠落（`idx=128`, `idx=299`）・ページ境界 HMAC 改ざん（`idx=127`, `idx=256`）の全 6 変異を 100% 検出し、既存 pin を即時失効させることを確認。
   - 第 1 ページ（`0..127`）取得後のハッシュ計算中に `Index.lock` が解放されていることを別スレッドのロック取得成功で実証した上で、ページ間の **(a) 新規バッチ追記**（固定済み確定接頭辞 `300` 件で正常完了）、**(b) 純粋な書込停止**（`Admission` 閉鎖により停止エラーで拒否し保存側へ結果を渡さない）、**(c) 書込停止 + 第 2 ページ改ざん**（後の破損を見落とさず `Projection.damage` をラッチして既存 pin も失効）の全 3 競合バリア試験に合格した。
5. **`yield`・低速送信中のロック非保持とキャンセル/例外時の資源解放**:
   - `Log.snapshot()` の `yield` 停止中、`History.events()` の `yield` 停止中、および ASGI `/api/session/records`・`/api/export/records.jsonl`・`/api/export/events.jsonl` の低速 `send` 待機中のいずれでも、別スレッドが `Index.lock.acquire(timeout=0.5)` に即座に成功（ロック非保持）することを確認。
   - ストリーム途中の `CancelledError` および送信例外後も `runner.readers == 0`・`Index.lock` 解放・`fd_delta == 0`・`weakref` GC 回収を確認。
6. **`auto` 時計参照（`Index.reference()`）の SQL 不発行と `O(1)` 性**:
   - `sqlite3.Connection.set_trace_callback` により、`128` 行（`2.171 µs`）・`1,024` 行（`2.238 µs`）・`4,096` 行（`2.184 µs`）の全規模で **発行 SQL 文数が厳密に `0` 件** かつ `O(1)` レイテンシであることを確認した。

---

## 3. A06 再確認・全 40 ゲート非回帰・局所性能

### 3.1 A06 `実Optimized` 2/3 完走報告の独立照合と同期バリア検証（`s2c.a06_nondeterminism_investigation`: PASS）

開発者提出記録（PR #24 追記）で報告された「`実Optimized`（AMD EPYC 9V74）における無変更 `probe_a06` の並走初回 `TimeoutError (line 584)` および単独再実行 `2/3` 完走（Trial 1 `AssertionError line 568`、Trial 2–3 `readers=0, fd_delta=0` で完走）」について、`aa53c50` 対 `dadbbd0` の 7 項目失敗テレメトリと同期バリアで照合した（生証拠：`docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_a06_recheck.json`）。

- **4 枠上限・30 秒送信期限・性能基準の不変性**: `app.py` の HTTP/WS 4 枠上限および `send_with_deadline(..., 30.0)` は一切緩和されていないことを AST/ソース検査および実測で確認（`timeouts_or_thresholds_relaxed = False`）。
- **F06 ロック取得の反転確認**: Regime 4 計測で `clock_acquires_index_lock` が **`aa53c50: False -> dadbbd0: True`** に改善され、4 並列読出し負荷下のエラーは `0` 件であった。
- **既知の非同期 teardown 競合との完全一致**:
  - `Standard` 通常負荷（Regime 1）では `aa53c50`・`dadbbd0` とも未変更ループ **3/3 走すべて `HTTP 429` ゼロ・`readers=0`・`fd_delta=0`** で完走。
  - 4 CPU ワーカー過負荷並走（Regime 2）では、`aa53c50` で **568 行パターン**（急切断 `iter 8` で `HTTP 429`）、`dadbbd0` で **584 行パターン**（急切断 10 回直後の cancel ループ `iter 0` が `runner.readers == 4` に当たり `HTTP 429` = 1 チャンク `< 5` で終了して `p_ev.wait()` がタイムアウト）を再現し、いずれも約 `21 ms` で `runner.readers == 0`・サーバー未処理例外 `0` 件に自然減衰した。
  - 同期バリア Regime 3a で teardown 中に 4 枠を保持すると 568 行・584 行の両シグネチャが 100% 決定的に再現し、同一過負荷下で `readers < 4` 解放を同期した Regime 3b では急切断 `20/20` + キャンセル `10/10` + 例外 `10/10` が全件 `HTTP 200`・リーク `0` で完走した。したがって、開発者の `実Optimized` 2/3 報告は PR #27 §2 で特定した **クライアント `socket.close()` とサーバー非同期 teardown の 4 枠 `HTTP 429` 重なりと同一原因** であり、`dadbbd0` の新規回帰やスロットリークではない。

### 3.2 全 40 必須監査ゲート評価一覧（39 PASS / 1 FAIL）

全 12 生 JSON ファイルおよび固定 wheel に対する `audit/control-p3-1-stage2-f05-f06/summarize.py` の評価結果（`docs/qa/independent-control-p3-1-stage2-f05-f06/evidence.json`）：

| 領域 | ゲート数 | 合否 | 主な検証結果 |
|---|---:|---|---|
| 固定 wheel・静的境界・テスト（`s2.live_wheel_*`, `s2.static_*`） | 4 | **4/4 PASS** | wheel SHA-256・84/84 ファイル一致、PR #26/#27 全 12 ファイル SHA 一致、4 枠/30 秒維持、バックエンド `248 passed`、`ruff` 0、フロントエンド `7 passed` + `vite build` 成功 |
| `CP3-S2-A01` 正本・確定端・派生索引 | 6 | **6/6 PASS** | SQLite 消失再構築、部分欠損、同種別/異種別 offset 置換、イベント欠落/偽挿入、時計改変、セグメント/HEAD 破損拒否 |
| `CP3-S2-A02` 耐久性・所有権・障害注入 | 5 | **5/5 PASS** | **実 `ext4`** 21 境界×`{EIO,ENOSPC,SIGKILL}`、**実 Linux カーネル `tmpfs` `ENOSPC`**、初回 `HEAD` 前隔離、`fork` 非継承・競合ゼロ差分、置換検出・停止後書込ゼロ |
| `CP3-S2-A03` 世代・巻戻し・状態遷移 | 4 | **4/4 PASS** | P2 `main` 対 Stage 2 多段シーク・保存復元・途絶・終端 `flush` 完全等価、pin 中旧世代隔離、孤立候補不採用、Stage 3 `operation_id` 引継ぎ |
| `CP3-S2-A04` 固定 wheel 完全等価性 | 3 | **3/3 PASS** | Alibaba `m_384` 全 `34,334` 正本レコード・厳密比較 `171,682` 件（許容誤差 `0.0`）不一致 `0`、行 `17,166` 別プロセス冷間復元不一致 `0`、PR #2 固定投影 `314,603` 比較不一致 `0` |
| `CP3-S2-A05` 有界メモリと性能 | 3 | **3/3 PASS** | 交互 3 走 Direct / WS `MAX`、キャッシュ上限順守、`auto` `277 B`、複数規模（2k/6k/18k）、`I-19` タグ包絡 5 条件（拒否/改名/集約ゼロ） |
| `CP3-S2-A06` 並行読出し・資源解放 | 3 | **3/3 PASS** | ASGI + 実 TCP 4 枠上限・5 件目拒否、低速 pin 中の書込/巻戻し分離、切断/キャンセル/例外 30 反復リークゼロ |
| PR #27 閉鎖維持ゲート（`s2c.*`） | 7 | **7/7 PASS** | PR #26 未変更反例対照、`F01`・`F02`・`F03`・**`F04`（旧 `F05` 反例含む）全件 PASS**、A06 再確認、局所性能 |
| **F05/F06 新規閉鎖ゲート（`s2f.*`）** | 4 | **3/4 PASS, 1 FAIL** | PR #27 `F05` 前後対照 **PASS**、全経路 pin 失効・`Admission`/`Projection` 分離・未確定 RAM 非迂回 **PASS**、`F06` 共通 `RLock`・128 件ページ照合・SQL 0 件 `auto` **PASS**、**未ポーリング発番不信/所有権喪失入場 (`s2f.f05_post_stop_latched_and_unpolled_admission`) FAIL (`CP3-S2-F07`)** |
| 全 12 生証拠横断整合（`s2.cross_evidence_consistency`） | 1 | **1/1 PASS** | 全 12 JSON の内部合否一致・`34,334` レコード数・固定 wheel SHA-256 横断一致 |

### 3.3 F05/F06 局所性能（`aa53c50` 対 `dadbbd0` 交互 3 走中央値、実 `ext4`）

実 `ext4` 上で修正前 `aa53c50` と修正後 `dadbbd0`（共通 `RLock` + 128 件ページ `Clock.state` + 0-SQL `Index.reference`）を交互に各 3 走測定した結果（総時計座標 `68,385` = Core `34,296` + Phase 2 `34,089`、生証拠：`docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_local_perf.json`）：

| 測定項目（実 `ext4`・交互 3 走中央値） | 修正前 `aa53c50` | 修正後 `dadbbd0` | 差分 / 評価 |
|---|---:|---:|---|
| `clocks` 単体 SQLite 容量（68,385 座標） | `5,828,608 B` (`85.232 B/coord`) | `5,828,608 B` (`85.232 B/coord`) | **`0 B`（スキーマ・HMAC 列不変）** |
| `Index.db` 全体容量（`offsets`+`events`+`clocks`） | `9,650,176 B` (`9.20 MiB`) | `9,650,176 B` (`9.20 MiB`) | **`0 B`** |
| 単発ランダム照会 `Clock.locate`（10,000 回） | `p50 = 19.380 µs` / `p99 = 72.678 µs` | **`p50 = 23.660 µs`** / `p99 = 80.221 µs` | `+4.28 µs`（`RLock` + `Projection` 検査込みで十分高速） |
| 単発逐次照会 `Clock.locate`（10,000 回） | `p50 = 19.405 µs` | **`p50 = 21.372 µs`** | `+1.97 µs` |
| `Index.add` 索引投入時間（34,334 レコード） | `1,904.369 ms` | **`1,914.314 ms`** | **`+0.52%`**（実質不変） |
| 手動保存 `Clock.state()` 128 件ページ照合（68,385 座標） | `361.272 ms` | **`372.459 ms`** | **`+11.19 ms` (`+3.1%`)** で 128 件ごとのロック解放を達成 |
| `auto` 保存参照取得 `Index.reference()` | `1.925 µs` | **`2.553 µs`** | **SQL 発行 `0` 件・`O(1)` 維持** |
| 実 `m_384` `Session.advance`（4,096 行 E2E） | `176.08 rows/s` | **`176.19 rows/s`** | **`+0.06%`（劣化なし）** |
| 実 `m_384` 4,096 行 `auto` 保存 / 手動保存 | `232.63 ms` / `1,347.44 ms` | **`229.02 ms`** / `1,419.63 ms` | 非回帰維持 |

### 3.4 A05 全体メモリ・スループット（P2 `main` `cf7c224` 対 Stage 2 `dadbbd0` 交互 3 走中央値、実 `ext4`）

| 指標（Alibaba `m_384` 34,333 行 + 終端 1 件, 交互 3 走中央値） | P2 `main` (`cf7c224`) | Stage 2 (`dadbbd0`) | 差分 / 評価 |
|---|---:|---:|---|
| 直接処理 終端 RSS (`VmRSS`) | `556,492 kB` | **`298,724 kB`** | **`-257,768 kB` (`-46.3%`)** |
| 直接処理 ピーク RSS (`VmHWM`) | `559,808 kB` | **`388,692 kB`** | **`-171,116 kB` (`-30.6%`)** |
| 10,000 行〜終端の RSS 増加傾き | `10,407.19 B/row` | **`2,451.10 B/row`** | **`-76.4%`** |
| 直接処理スループット | `152.74 rows/s` | **`167.48 rows/s`** | **`+9.7%`** |
| WS 付き `MAX` 終端 RSS (`VmRSS`) | `535,220 kB` | **`280,024 kB`** | **`-255,196 kB` (`-47.7%`)** |
| WS 付き `MAX` スループット | `127.68 rows/s` | **`134.03 rows/s`** | **`+5.0%`** |
| `auto` 保存 時計参照部 (`adapter.json`) | `1,590,788 B` | **`277 B`** | `O(N) -> O(1)`（固定 host 部 `1,625,888 B`） |
| SQLite 消失時の冷間 `History.recover`（34,334 件） | N/A | **`4.879 s`** | 68,385 座標の HMAC 再構築を含め約 4.9 秒 |

---

## 4. 監査器の自己検証・未実施事項・Stage 3 引継ぎ・再閉鎖条件

### 4.1 動的判定集計器と 180 件の自己検証試験（既存 111 件 + 新規 69 件 = 全 180 件 PASS）

- **過去監査器の完全維持**: PR #26 `test_stage2_summarizer.py`（50 件）および PR #27 `test_closure_summarizer.py`（61 件）を無変更で実行し `111 passed` を確認。
- **F05/F06 閉鎖集計器（全 40 必須ゲート）と新規 69 件の自己検証試験**: `audit/control-p3-1-stage2-f05-f06/summarize.py` および `test_f05_f06_summarizer.py`（69 件）を追加し、合計 **`180 passed`** を確認：
  1. 実生証拠に対する `NO-GO`（終了コード `1`、`39/40` ゲート合格、`F01〜F06` 全 `CLOSED`、新規 Major `CP3-S2-F07` 導出）の検証。
  2. 健全対照フィクスチャに対する `GO`（終了コード `0`）の検証。
  3. **前回 36 ゲート + 追加 4 ゲート = 全 40 必須ゲートすべてに対する単一失敗注入変異試験**（いずれか 1 ゲートでも失敗すると必ず `GO -> NO-GO`・終了コード `1` に反転）。
  4. `closure_a06_recheck.json` の閾値緩和（`timeouts_or_thresholds_relaxed=True`）・4 枠変更・30 秒期限変更注入時の `NO-GO` 拒否。
  5. 全 12 生 JSON ファイル個別の欠損・破損 JSON・非オブジェクト型・型混乱（`"true"` / `1` / `bool` の整数混入）・`all_passed` ヘッダ矛盾に対する `NO-GO` / `INDETERMINATE`（終了コード `1` または `2`）否定試験。
  6. `--require-route Optimized` 指定時に非適格 Xeon ホストを `GO` にせず `INDETERMINATE`（終了コード `2`）で拒否することの検証。
  7. `audit/control-p3-1-stage2-f05-f06/README.md` 内の全 CLI 再現コマンドと実装 `argparse` パーサの自動整合検証。

### 4.2 未実施事項・適用境界

1. **`実Optimized` 実行経路での独立検証**: 監査ホスト（`Intel Xeon @ 2.30GHz`）が非適格のため未検証（Standard フォールバック非算入）。
2. **実機物理電源断および仮想ブロックデバイス揮発キャッシュ消失試験**: コンテナ権限境界（`loop`/`dm-flakey` 非許可）のため未実施。`SIGKILL` 試験は物理電源断耐久性の証明として扱わない。
3. **`ext4` / 実 Linux カーネル容量制限 `tmpfs` 以外のファイルシステム（XFS, Btrfs, NFS 等）**: 未実施。
4. **P3.1 後続 Stage の課題（今回の判定対象外）**: 本監査は **Stage 2 の最終閉鎖・Stage 3 移行可否** を対象とし、P3.1 全体の最終承認ではない（Stage 4 の手動保存 `timeline.jsonl` 有界化、Stage 5 の 100 万行定常耐久試験・正式性能ゲートは後続 Stage に維持）。

### 4.3 Stage 3 への必須引継ぎ事項

1. **`CP3-S3-H01`（`operation_id` 付き制御操作の冪等再送排除と結果照会）**: Stage 3（`/api/v2`）でクライアント再送を導入する前に必須。
2. **`CP3-S3-H02`（`/ws/v2` 有界テール同期への移行）**: 旧 `/ws` 冷間全件再同期（`24.09 s` / 34,334 行）の `Log` スライス 1 行読出しを、Stage 3 `/ws/v2` の有界初期同期へ置き換えること。
3. **`CP3-S3-H03`（`/api/v2` ページング・`/ws/v2` における統一 `Admission`・`Projection` 入場契約と 4 枠上限の維持）**: 事前 `GET /api/session` ポーリングに依存しない入場時健全性検査と 4 枠読出し上限を `/api/v2` でも維持すること。

### 4.4 `CP3-S2-F07` の最小閉鎖条件

以下の最小修正により、`CP3-S2-F07` を閉鎖して Stage 2 最終閉鎖を完了できる：

1. **HTTP / EXPORT / WS 入場時の発番・リース直接検証**: `Runner.require_history()`（`runner.py:191-196`）において、(a) `self.lock.locked()` の真偽にかかわらずアクティブな所有リースを検証して `StorageOwnershipError` を `self.revisions.latch_error(...)` にラッチし、(b) `self.revisions.admission.require_open()` だけでなく `self.revisions.require_healthy()`（ディスク上の `state/revision.json` 再検査を含む）を実行してからヘッダー送信前に `HTTP 409` / WS `1013` で拒否すること。
2. **内部直接読出しおよびストリーム途中所有権喪失の扱い**: (a) `Runner` にバインドされた `Session` / `History` の内部直接読出し（`Log.snapshot`, `Log.__getitem__`, `History.iterate`）でも未ポーリングの発番不信・所有権喪失時に RAM キャッシュ行を返さないこと、(b) `History._iterate()`（`history.py:655-658`）で `StorageOwnershipError`（`OWNERSHIP_LOST`）が発生した場合は `STORAGE_IO_ERROR` への上書きや `projection.invalidate()`（偽の `read_fault` 記録）を行わず、`self.admission.stop(exc)` により `OWNERSHIP_LOST` として停止ラッチすること。
