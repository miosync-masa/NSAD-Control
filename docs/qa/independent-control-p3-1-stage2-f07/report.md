# Control-P3.1 Stage 2 — F07 独立最終閉鎖監査報告書（PR #24 / `28d3d31`）

## 0. 総合判定・監査対象・環境

| 項目 | 内容 |
|---|---|
| 監査 ID | `independent-control-p3-1-stage2-f07-20261212` |
| 監査担当 | Carbon（独立 QA） |
| 対象リポジトリ / PR | `miosync-masa/NSAD-Control` — Draft PR #24 (`design/control-p3-1-bounded-history`) |
| 過去独立監査 PR | PR #26（`8f5822c`, `NO-GO`: `F01〜F04`）、PR #27（`aa53c50`, `NO-GO`: `F05, F06`）、PR #28（`dadbbd0`, `NO-GO`: `F07`） |
| 基準 `main` | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 修正前監査対象 HEAD | `dadbbd05fa25ed12c2b0c5e7d615185c695f29de` (`dadbbd0`) |
| 製品修正コミット | `23aba9afc2ad60e1e836622e8aa3ea98aecfeaa7` (`23aba9a`) |
| 修正後監査対象 HEAD | `28d3d31a537633431593d81f0d9868c38f3028fd` (`28d3d31`) |
| 固定 NSAD ソース / wheel SHA-256 | `cc892877e63a3080b7bddf575c0b965f155cbbb3` / `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（84/84 ファイル一致） |
| **総合判定（Stage 2 最終閉鎖・Stage 3 移行可否）** | **`GO`**（動的集計器終了コード **`0`** — Linux 実 `ext4` + 実 Linux カーネル容量制限 `tmpfs` / `Standard` 経路独立確認済み；※P3.1 全体の最終承認とは区別する） |
| 必須監査ゲート集計 | 全 **`42` ゲート**（前回 `40` + 新規 `F07` `2`）中 **`42` 合格 / `0` 失敗** |
| 旧所見 `F01`〜`F07` 閉鎖状態 | `CP3-S2-F01`〜`CP3-S2-F07` **全 7 件 `CLOSED`** |
| 新規所見内訳 | Critical `0` 件 / Major `0` 件 / Minor `0` 件 |
| 製品コード・固定 wheel・既存試験の変更 | **ゼロ**（監査成果物は独立ブランチ・別 PR に分離、PR #24 未マージ、Stage 3 未着手） |

### 監査環境と実行経路・ファイルシステム境界

- **OS / カーネル / Python**: `Linux-6.18.65-x86_64-with-glibc2.39`（Ubuntu 24.04）、Python `3.13.18`（`numpy 2.5.5`, `scipy 1.18.1`, `scikit-learn 1.9.1`, `numba 0.68.1`, `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`）。
- **検証ファイルシステム（開発者環境で未実施だった実 FS 試験の独立補完）**:
  - **実 `ext4`**（`/dev/vda` 上の独立作業領域）で耐久性・`fsync`・`SIGKILL`・全 34,334 行逐次オラクル・交互 3 走メモリ/局所性能・F07 全 105 初回接触試験を実施。
  - **実 Linux カーネル容量制限 `tmpfs`**（`unshare -Ur -m` による `size=1024k` / `size=1536k` 実マウント）で、開発者環境（`overlayfs` / `unshare` 制限）では未成立のまま保持されていた実カーネル `ENOSPC` 試験（`CP3-S2-A02` および `F03` 全ケース）を独立実行し、すべて合格を確認した。
- **CPU / NSAD 実行経路**: 監査ホスト `Intel(R) Xeon(R) CPU @ 2.30GHz`（2 vCPU）では `Standard` 経路が `VERIFIED` であり、`Optimized` 指定時は固定 wheel が `Standard`（`"reason": "unverified environment"`）へフォールバックする。**Standard フォールバックを Optimized 合格に算入せず、Carbon 独立承認の実行経路は `["Standard"]` に限定**し、`実Optimized` は独立未検証として分離記録した（開発者提出記録では AMD EPYC 9V74 上で `実Optimized` 実行済み）。
- **過去プローブ・失敗証拠の完全保全**: PR #26（6 ファイル）・PR #27（6 ファイル）・PR #28（7 ファイル）の **全 19 ファイルの SHA-256 完全一致** を [`static_and_tests.json`](raw/static_and_tests.json) で自動検証し、過去の全生証拠ディレクトリおよび今回のプローブ調整前生出力（[`pre_probe_fix_closure_f07_unpolled_admission.json`](raw/pre_probe_fix_closure_f07_unpolled_admission.json)）を一切削除せず保全した。

---

## 1. F01〜F07 の閉鎖状態と F07 独立閉鎖監査

### 1.1 F01〜F07 全 7 件の閉鎖状態サマリ

| 所見 ID | 出典 | 概要 | `28d3d31` 閉鎖判定 | 独立検証根拠 |
|---|---|---|---|---|
| `CP3-S2-F01` | PR #26 Major | 異種別有効セグメント行への SQLite `offsets` 置換による偽造行公開・保存 | **CLOSED** | [`closure_f01_f04.json`](raw/closure_f01_f04.json) (`f01_expanded_closure_matrix`: 10/10 変異 PASS) |
| `CP3-S2-F02` | PR #26 Major | 派生 SQLite `clocks` 改変の正本 JSONL 逆流・不正チェックポイント公開 | **CLOSED** | [`closure_f01_f04.json`](raw/closure_f01_f04.json) (`f02_expanded_closure_matrix`: 8/8 変異 + 再構築一致 PASS) |
| `CP3-S2-F03` | PR #26 Major | 初回 `HEAD` 確定前 `ABORTED` による孤立世代残存と既存保存復元阻害 | **CLOSED** | [`closure_f01_f04.json`](raw/closure_f01_f04.json)（**実 `ext4`** EIO 4 境界 + **実カーネル `tmpfs`** `ENOSPC` + `SIGKILL` 5 境界 PASS） |
| `CP3-S2-F04` | PR #26 Minor | 後続書込障害時の確定済み既存 pin 途中切断 | **CLOSED** | 純書込障害後も確定済み `128/128` 行完走・`G0`/`G1` 世代横断維持を確認 |
| `CP3-S2-F05` | PR #27 Major | `Clock` 索引破損時の既存 pin 継続と `PERSISTENCE_INDETERMINATE` 保存停止後の新規読出し受理 | **CLOSED** | [`closure_f05_admission_projection.json`](raw/closure_f05_admission_projection.json)（全 **4/4** ケース PASS） |
| `CP3-S2-F06` | PR #27 Minor | 共有 SQLite 接続上の `Clock` ロック非対称性 | **CLOSED** | [`closure_f06_lock_contract.json`](raw/closure_f06_lock_contract.json)（共通 `RLock`・128 件ページ照合・`yield` 非保持・`auto` SQL `0` 件 全 **4/4** PASS） |
| **`CP3-S2-F07`** | **PR #28 Major** | **事前 `GET /api/session` 照会なしの発番不信・所有権喪失における新規読出し通過・途中切断・偽 `read_fault` 汚染** | **CLOSED** | [`closure_f05_admission_projection.json`](raw/closure_f05_admission_projection.json) (**4/4**) + [`closure_f07_unpolled_admission.json`](raw/closure_f07_unpolled_admission.json)（前後対照・独立初回接触 **105/105**・途中移動・復元世代・並行発番 全 **3/3** PASS） |

### 1.2 PR #28 未変更プローブ（`628eea04...`）による `dadbbd0` 対 `28d3d31` 修正前後対照（`s2f7.unmodified_pr28_f07_before_vs_after`: PASS）

PR #28 の `probe_f05_admission_and_projection.py`（SHA-256 `628eea0494f32e93398b3b01e4d603958bca52f6e65a819d1ebac50b5bd5a125`、バイト変更なし）を修正前 `dadbbd0`（分離 worktree）と修正後 `28d3d31` に対して同一実 `ext4` 上で対照実行した結果：

| 未変更反例項目（事前 `GET /api/session` ポーリングなし） | 修正前 `dadbbd0`（失敗対照） | 修正後 `28d3d31`（成功対照） |
|---|---|---|
| プローブ総合合否 | `all_passed=False` (`3/4` 合格) | **`all_passed=True` (`4/4` 合格)** |
| `state/revision.json` 欠損・破損・巻戻り時の新規 HTTP/EXPORT 4 経路 | 全 4 経路 **`HTTP 200`**（全件本文返却） | 全 4 経路 **`HTTP 409`**（診断 JSON のみ） |
| 発番不信時の内部キャッシュ読出し（`session.records[0]`） | 拒否されず成功 | **`RevisionStateError` で即時拒否** |
| `state/revision.json` 欠損時の新規 WebSocket `/ws` | `accept` + `"hello"` 送信後に `1011` | **`accept` 前（`"hello"` なし）に `1013` 拒否** |
| 保存領域ルート移動（`OWNERSHIP_LOST`）時の初回 HTTP/EXPORT 読出し | `HTTP 200` ヘッダー送信後に途中切断（`99 B` / `0 B`） | **応答開始前に全 4 経路 `HTTP 409`** |
| 所有権喪失時の停止分類および `history_access.read_fault` | `STORAGE_IO_ERROR` に誤上書き + **偽の `read_fault` をラッチ** | **`OWNERSHIP_LOST` を正確に記録 + `read_fault = null`** |

### 1.3 コード監査および独立初回接触 105 ケース・途中移動・復元世代・並行発番の検証（`s2f7.isolated_first_touch_and_pin_ownership_matrix`: PASS）

1. **修正機構のコード監査（製品修正 `23aba9a`）**:
   - 全稼働世代が共有する `Admission`（`backend/nsad_control/history.py:82-128`）に `verify_revision`（`RevisionCounter._verify_reader`）と `StorageLease` を結合し、`Runner.require_history()`・`Log.snapshot()`・`Log.__getitem__()`・`History.iterate()`・`History.page()`・`History.events()`・`Clock.coordinate()`（`Projection.clock_read(pinned=False)` 経由）の全読出し入口を **`Admission.require_read()`** に統一したことを確認。
   - `Admission.require_read()` は `self.lock`（共通 `RLock`）下で (1) `require_open()`、(2) `check_owner()`（`runner.lock.locked()` に依存せず `lease.verify_still_valid()` を直接検証）、(3) `not lease.persistence_healthy` の `PERSISTENCE_INDETERMINATE` ラッチ、(4) `_refresh_from_disk(live_read=True)` による `state/revision.json` および `.revision-initialized` のディスク再検査（全保存走査を行わず、かつ並行発番中の値を `self.value` に公開しない）、(5) 発番読取り中のルート移動を `MISSING` より優先させる再度の `check_owner()`、(6) `require_open()` を実行する。
   - 既存 pin の行進行検査 `Projection.check_pin()`（`history.py:144-148`）にも `self.admission.check_owner()` が追加され、さらに `History.directory()`（`history.py:440-443`）および `History._iterate()`（`history.py:690-697`）が `StorageOwnershipError` を `Projection.invalidate()` より前に捕捉して `admission.stop(exc, replace=True)` で処理するため、ルート移動時に既存 pin を次行返却前に中断しつつ `Projection.damage`（`read_fault`）を一切汚染しないことを確認した。

2. **7 種ディスク障害 × 15 経路 = 全 105 独立初回接触（Strict First-Touch）試験（`105/105` PASS）**:
   - 先行読出しによるラッチの持ち越しを完全に排除するため、**105 試行すべてで新規サーバー・新規セッション（`rev >= 1`、RAM キャッシュ充填済み、`admission.error is None`）を立ち上げ、当該経路を障害注入後の厳密な最初の 1 操作として検証**した：
     - **障害モード（7 種）**: `MISSING`（`revision.json` 削除）、`CORRUPTED_JSON`（不正 JSON `"{"`）、`CORRUPTED_BOOL`（`{"last_rev": true}` 型不正）、`CORRUPTED_MARKER_PENDING`（使用済み領域での `.revision-initialized` `initializing-control-p1.1` 矛盾標識）、`ROLLED_BACK`（`last_rev=0 < floor=1`）、`OWNERSHIP_LOST_RENAME`（保存領域ルート移動）、**`OWNERSHIP_LOST_ALIAS_REPOINT`（シンボリックリンク別名で起動後にリンク先をおとりディレクトリへ原子置換）**。
     - **実 TCP Uvicorn 5 経路（`7 × 5 = 35/35` PASS）**: `/api/session/records`・`/api/session/control-log`・`/api/export/records.jsonl`・`/api/export/events.jsonl`（すべて生ソケット上でヘッダーから `HTTP/1.1 409`・`{"detail": ...}` のみ）、および実 TCP WebSocket `/ws`（`"hello"` 受信ゼロで接続拒否）。
     - **ASGI WS `1013` + 内部直接入口 9 経路（`7 × 10 = 70/70` PASS）**: ASGI `/ws`（close code `1013`）、`h.records[0]`（RAM キャッシュ単行）、`h.control[:1]`（スライス）、`next(iter(h.records))`、`h.records.snapshot()`、`h.control.snapshot()`、`h.iterate("records", 0, 1)`、`h.page(gen, 0, 4)`、`list(h.events(gen, "decision", 0, 8))`、`h.index.clocks["core"].locate(0)`（確定時計座標）。
     - 全 105 試行において、初回接触直後に期待どおりの停止ステータス（`MISSING` / `CORRUPTED` / `ROLLED_BACK` / `OWNERSHIP_LOST`）がラッチされ、`h.read_failed == False`（`history_access.read_fault == null`）、`readers == 0`、状態診断 4 API（`/api/session`, `/api/system`, `/api/health`, `/api/checkpoints`）すべて `HTTP 200`、かつ旧パス・移動先・おとりディレクトリへの書込差分 `0` を確認した。

3. **進行中 pin の途中所有権喪失・チェックポイント復元後世代・並行発番安全性（PASS）**:
   - 1 チャンク送信後に宙吊り待機中の ASGI `/api/export/records.jsonl` ストリームに対し、保存領域ルートを移動しておとり空ディレクトリを配置（`swap=True`）した結果、次チャンク送出前に `OWNERSHIP_LOST` で中断し、`read_fault == null`・`readers == 0`・おとりディレクトリ空を維持した。
   - `POST /api/checkpoints/{id}/restore` による復元後世代 `h_rest` にも同一の `runner.revisions.admission`（`verify_revision` + `lease`）が結合され、事前ポーリングなしの `MISSING` / `OWNERSHIP_LOST` が初回 `HTTP 409`（`read_fault == null`）で拒否されることを確認した。
   - 4 並列読出しスレッドが連続して `runner.require_history()` を呼び出す中（計 **`128,000+` 回照会**）で前方・後方交互シーク（発番列 `[0, 1, 1, 2, 2, 3, 3, 4, 4]`）を並行実行し、読出しエラー **`0` 件**・未確定リビジョンの漏洩なしを確認した。

---

## 2. 全 42 必須監査ゲート評価一覧（42 PASS / 0 FAIL）

| 領域 | ゲート数 | 合否 | `28d3d31` 独立検証結果 |
|---|---:|---|---|
| 固定 wheel・静的境界・全試験（`s2.live_wheel_*`, `s2.static_*`） | 4 | **4/4 PASS** | wheel SHA・84/84 ファイル一致、PR #26/#27/#28 全 19 ファイル SHA 一致、4 枠/30 秒維持、バックエンド **`298 passed, 0 failed`**、`ruff` 0、フロントエンド `7 passed` + build 成功 |
| `CP3-S2-A01` 正本・確定端・派生索引 | 6 | **6/6 PASS** | SQLite 消失再構築、部分欠損、同種別/異種別 offset 置換、イベント欠落/偽挿入、時計改変、セグメント/HEAD 破損拒否 |
| `CP3-S2-A02` 耐久性・所有権・障害注入 | 5 | **5/5 PASS** | **実 `ext4`** 21 境界×`{EIO,ENOSPC,SIGKILL}`、**実 Linux カーネル `tmpfs` `ENOSPC`**、初回 `HEAD` 前隔離、`fork` 非継承・競合ゼロ差分、置換検出・停止後書込ゼロ |
| `CP3-S2-A03` 世代・巻戻し・状態遷移 | 4 | **4/4 PASS** | P2 `main` 対 Stage 2 多段シーク・保存復元・途絶・終端 `flush` 完全等価、pin 中旧世代隔離、孤立候補不採用、Stage 3 `operation_id` 引継ぎ |
| `CP3-S2-A04` 固定 wheel 完全等価性 | 3 | **3/3 PASS** | Alibaba `m_384` 全 `34,334` 正本レコード・厳密比較 `171,682` 件（許容誤差 `0.0`）不一致 `0`、行 `17,166` 別プロセス冷間復元不一致 `0`、PR #2 固定投影 `314,603` 比較不一致 `0` |
| `CP3-S2-A05` 有界メモリと性能 | 3 | **3/3 PASS** | 交互 3 走 Direct / WS `MAX`、キャッシュ上限順守、`auto` `277 B`、複数規模（2k/6k/18k）、`I-19` タグ包絡 5 条件（拒否/改名/集約ゼロ） |
| `CP3-S2-A06` 並行読出し・資源解放 | 3 | **3/3 PASS** | ASGI + 実 TCP 4 枠上限・5 件目拒否、低速 pin 中の書込/巻戻し分離、切断/キャンセル/例外 30 反復リークゼロ |
| PR #27 閉鎖維持ゲート（`s2c.*`） | 7 | **7/7 PASS** | PR #26 未変更反例対照、`F01`〜`F04` 全件 PASS（実 `ext4` + 実カーネル `tmpfs` 含む）、A06 再確認、局所性能 |
| PR #28 `F05/F06` 閉鎖ゲート（`s2f.*`） | 4 | **4/4 PASS** | PR #27 `F05` 前後対照、全経路 pin 失効・`Admission`/`Projection` 分離、**未変更 PR #28 未ポーリング入場検査 (`4/4` PASS)**、`F06` 共通 `RLock`・128 件ページ・0-SQL `auto` |
| **F07 最終閉鎖ゲート（`s2f7.*`）** | 2 | **2/2 PASS** | PR #28 未変更プローブ `dadbbd0 (3/4)` 対 `28d3d31 (4/4)` 前後対照、7 障害×15 経路 = **105/105 独立初回接触**・途中移動・復元世代・並行発番 |
| 全 13 生証拠横断整合（`s2.cross_evidence_consistency`） | 1 | **1/1 PASS** | 全 13 JSON の内部合否一致・`34,334` レコード数・固定 wheel SHA-256 横断一致 |

---

## 3. 局所読出し入場コストおよび全体メモリ・スループット測定（実 `ext4`・交互 3 走中央値）

### 3.1 F07 局所読出し入場・時計索引性能（`dadbbd0` 対 `28d3d31` 交互 3 走中央値、実 `ext4`）

生証拠：[`docs/qa/independent-control-p3-1-stage2-f07/raw/closure_local_perf.json`](raw/closure_local_perf.json)（総時計座標 `68,385` = Core `34,296` + Phase 2 `34,089`）

| 測定項目（実 `ext4`・単独負荷・交互 3 走中央値） | 修正前 `dadbbd0` | 修正後 `28d3d31` | 差分 / 評価 |
|---|---:|---:|---|
| 入場検査 `runner.require_history()`（1,000 回） | `p50 = 16.532 µs` / `p99 = 65.182 µs` | **`p50 = 96.247 µs`** / `p99 = 212.407 µs` | `+79.7 µs`（`revision.json` + 標識読取り + root `fstat`/`stat` 2 回分の実 `ext4` コスト） |
| キャッシュ単行読出し `records[127]`（1,000 回） | `p50 = 132.017 µs` / `p99 = 316.111 µs` | **`p50 = 349.023 µs`** / `p99 = 690.210 µs` | `+217.0 µs`（入場検査 + 行返却前の所有権照合） |
| 128 行読出し `records.snapshot(0, 128)`（100 回） | `p50 = 10.833 ms` / `p99 = 15.041 ms` | **`p50 = 18.458 ms`** / `p99 = 22.912 ms` | `+7.63 ms`（1 行あたり約 `+60 µs` の所有権照合；十分高速） |
| `clocks` / `Index.db` 全体 SQLite 容量（68,385 座標） | `5,828,608 B` / `9,650,176 B` | **`5,828,608 B` / `9,650,176 B`** | **`0 B`（容量増ゼロ）** |
| 単発ランダム照会 `Clock.locate`（10,000 回） | `p50 = 23.403 µs` | **`p50 = 24.173 µs`** | `+0.77 µs`（実質不変） |
| 手動保存 `Clock.state()` 128 件ページ照合（68,385 座標） | `366.284 ms` | **`363.562 ms`** | 劣化なし（128 件ごとのロック解放維持） |
| `auto` 保存参照取得 `Index.reference()` | `2.518 µs` | **`2.639 µs`** | **SQL 発行 `0` 件・`O(1)` 維持** |
| 実 `m_384` `Session.advance`（4,096 行 E2E） | `189.76 rows/s` | **`186.58 rows/s`** | **`-1.7%`（通常変動範囲内・非回帰）** |
| 実 `m_384` 4,096 行 `auto` 保存 / 手動保存 | `214.54 ms` / `1,087.42 ms` | **`223.13 ms` / `1,106.71 ms`** | 非回帰維持 |

### 3.2 A05 全体メモリ・スループット（P2 `main` `cf7c224` 対 Stage 2 `28d3d31` 交互 3 走中央値、実 `ext4`）

生証拠：[`docs/qa/independent-control-p3-1-stage2-f07/raw/a05_memory_and_perf.json`](raw/a05_memory_and_perf.json)

| 指標（Alibaba `m_384` 34,333 行 + 終端 1 件, 交互 3 走中央値） | P2 `main` (`cf7c224`) | Stage 2 (`28d3d31`) | 差分 / 評価 |
|---|---:|---:|---|
| 直接処理 終端 RSS (`VmRSS`) | `556,140 kB` | **`300,408 kB`** | **`-255,732 kB` (`-46.0%`)** |
| 直接処理 ピーク RSS (`VmHWM`) | `560,004 kB` | **`388,428 kB`** | **`-171,576 kB` (`-30.6%`)** |
| 10,000 行〜終端の RSS 増加傾き | `10,407.58 B/row` | **`2,505.04 B/row`** | **`-75.9%`** |
| 直接処理スループット | `160.19 rows/s` | **`181.00 rows/s`** | **`+13.0%`** |
| WS 付き `MAX` 終端 RSS (`VmRSS`) | `535,212 kB` | **`280,288 kB`** | **`-254,924 kB` (`-47.6%`)** |
| WS 付き `MAX` スループット | `138.43 rows/s` | **`144.41 rows/s`** | **`+4.3%`** |
| `auto` 保存 時計参照部 (`adapter.json`) | `1,590,788 B` | **`277 B`** | `O(N) -> O(1)`（固定 host 部 `1,625,888 B`） |
| SQLite 消失時の冷間 `History.recover`（34,334 件） | N/A | **`4.390 s`** | 68,385 座標の HMAC 再構築込みで約 4.4 秒 |

---

## 4. 監査器の自己検証・保全証拠・未実施事項・Stage 3 引継ぎ

### 4.1 動的判定集計器と 251 件の自己検証試験（既存 180 件 + 新規 71 件 = 全 251 件 PASS）

- **過去 3 監査ラウンドの自己検証 180 件を無変更維持**: PR #26（50 件）+ PR #27（61 件）+ PR #28（69 件）= `180 passed` を無変更で確認（過去生証拠に対する `NO-GO` / 終了コード `1` 再現を含む）。
- **F07 最終閉鎖集計器（全 42 必須ゲート）と新規 71 件の自己検証試験**: [`audit/control-p3-1-stage2-f07/summarize.py`](../../../audit/control-p3-1-stage2-f07/summarize.py) および [`test_f07_summarizer.py`](../../../audit/control-p3-1-stage2-f07/test_f07_summarizer.py)（71 件）を追加し、合計 **`251 passed`** を確認：
  1. 実生証拠（`28d3d31`）に対する `GO`（終了コード `0`、`42/42` ゲート合格、`F01〜F07` 全 `CLOSED`、`approved_routes=["Standard"]`）の検証。
  2. **全 42 必須ゲートすべてに対する単一失敗注入変異試験**（41 JSON ゲート + 1 固定 wheel ピン不一致のどれか 1 つでも失敗すると必ず `GO -> NO-GO`・終了コード `1` に反転）。
  3. A06 制限・期限緩和注入時の `NO-GO` 拒否、および全 13 生 JSON ファイル個別の欠損・破損 JSON・非オブジェクト型・`bool`/`int` 型混乱・`all_passed` ヘッダ矛盾に対する `NO-GO` / `INDETERMINATE`（終了コード `1` または `2`）否定試験。
  4. `--require-route Optimized` 指定時に非適格 Xeon 環境を `GO` にせず `INDETERMINATE`（終了コード `2`）で拒否することの検証。
  5. [`audit/control-p3-1-stage2-f07/README.md`](../../../audit/control-p3-1-stage2-f07/README.md) 内の全 CLI 再現コマンドと実装 `argparse` パーサの自動整合検証。

### 4.2 保全した再測定前プローブ出力の記録

`probe_f07_closure.py` 初回実行時、製品側の全 105 初回接触試験（実 TCP `35/35`・内部 `70/70`）および `125,098` 回の並行読出し検査（エラー `0` 件）はすべて成功していた一方、プローブ側のアサーション 2 箇所（JSON 書出後に `0` 終了する旧プローブに対し `returncode == 1` を期待していた点、および前方・後方交互シークの発番列 `[0, 1, 1, 2, 2, 3, 3, 4, 4]` に狭義単調増加を期待していた点）で `all_passed=false` となった。この初回生出力は削除せず [`pre_probe_fix_closure_f07_unpolled_admission.json`](raw/pre_probe_fix_closure_f07_unpolled_admission.json) としてそのまま保全した。

### 4.3 未実施事項（独立承認範囲から除外）と P3.1 全体との区別

1. **`実Optimized` 実行経路での独立検証**: Carbon 監査ホスト（`Intel Xeon @ 2.30GHz`）が非適格のため未検証（Standard フォールバック非算入；開発者側 AMD EPYC 9V74 実測は開発者証拠として区別）。
2. **実機物理電源断および仮想ブロックデバイス揮発書込消失クラッシュ試験**: コンテナ権限境界（`loop`/`dm-flakey` 非許可）のため未実施。`SIGKILL` 試験は物理電源断耐久性の証明として扱わない。
3. **`ext4` / 実 Linux カーネル容量制限 `tmpfs` 以外のファイルシステム（XFS, Btrfs, NFS 等）**: 未実施。
4. **P3.1 後続 Stage との区別**: 本 `GO` 判定は **Control-P3.1 Stage 2 の最終閉鎖および Stage 3 への移行承認** であり、Control-P3.1 全体の最終承認ではない（Stage 4 の手動チェックポイント `timeline.jsonl` 有界化、Stage 5 の 100 万行定常耐久試験・正式性能ゲートは既定の後続 Stage 対象）。

### 4.4 Stage 3 への必須引継ぎ事項

1. **`CP3-S3-H01`（`operation_id` 付き制御操作の冪等再送排除と結果照会）**: Stage 3（`/api/v2`）で自動再送を導入する前に必須。
2. **`CP3-S3-H02`（`/ws/v2` 有界テール同期への切替）**: 旧 `/ws` 冷間全件再同期（`25.62 s` / 34,334 行）の `Log` スライス 1 行読出しコストを Stage 3 `/ws/v2` の有界初期同期へ置き換えること。
3. **`CP3-S3-H03`（`/api/v2` ページング・`/ws/v2` における統一 `Admission.require_read`・`Projection` 契約と 4 枠上限の維持）**: Stage 2 で確立した事前ステータス照会に依存しない `Admission.require_read()` 入場検査・世代別 `Projection` 失効・4 枠読出し上限を Stage 3 の `/api/v2` および `/ws/v2` でも維持すること。
