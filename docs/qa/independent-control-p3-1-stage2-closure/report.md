# Control-P3.1 Stage 2 独立閉鎖監査報告書（PR #24 / `aa53c50`）

## 0. 総合判定・監査対象・環境

| 項目 | 内容 |
|---|---|
| 監査 ID | `independent-control-p3-1-stage2-closure-20261212` |
| 監査担当 | Carbon（独立 QA） |
| 対象リポジトリ / PR | `miosync-masa/NSAD-Control` — Draft PR #24 (`design/control-p3-1-bounded-history`) |
| 前回独立監査 PR | PR #26 (`8184c51969636014b45a7c4bccfc2e3492ee0388`, 判定 `NO-GO`) |
| 基準 `main` | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 修正前監査対象 HEAD | `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`（初回製品コミット `b5a3cc2`） |
| 修正後製品コミット | `480f8e95d52807d3429f6c1a16419b954e98f3b5` (`480f8e9`) |
| 修正後監査対象 HEAD | `aa53c505c4c86dbde49af10c3750b16989845c45` (`aa53c50`) |
| 固定 NSAD ソース / wheel SHA-256 | `cc892877e63a3080b7bddf575c0b965f155cbbb3` / `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（84/84 ファイル一致） |
| **総合判定（Stage 3 移行可否）** | **`NO-GO`**（集計器終了コード `1` — `CP3-S2-F01`・`F02`・`F03` は閉鎖完了、`CP3-S2-F04` は部分閉鎖・残存 Major `CP3-S2-F05` 1 件） |
| 必須監査ゲート集計 | 全 `36` ゲート（基準 `29` + 閉鎖 `7`）中 **`35` 合格 / `1` 失敗**（`s2c.f04_expanded_closure_matrix`） |
| 所見内訳 | Critical `0` 件 / **Major `1` 件（`CP3-S2-F05`）** / **Minor `1` 件（`CP3-S2-F06`）** |
| 製品コード・固定 wheel・既存試験の変更 | **ゼロ**（監査成果物は独立ブランチ・別 PR に分離、PR #24 未マージ、Stage 3 未着手） |

### 監査環境と実行経路の分離

- **OS / カーネル / Python**: `Linux-6.18.65-x86_64-with-glibc2.39`（Ubuntu 24.04）、Python `3.13.18`（`numpy 2.5.5`, `scipy 1.18.1`, `scikit-learn 1.9.1`, `numba 0.68.1`, `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`）。
- **検証ファイルシステム**:
  - **実 `ext4`**（`/dev/vda` 上の独立ワークスペース）で耐久性・`fsync`・`SIGKILL`・性能・オラクル全試験を実施。
  - **実 Linux カーネル容量制限 `tmpfs`**（`unshare -Ur -m` による `size=1024k` / `size=1536k` 実マウント）で、開発者環境ではサンドボックス制約によりスキップされていた実カーネル `ENOSPC` 試験（`CP3-S2-A02` および `F03` 初回世代隔離）を独立実施。
- **CPU / NSAD 実行経路**: `Intel(R) Xeon(R) CPU @ 2.30GHz`（2 vCPU）。`Standard` 経路は `VERIFIED`。`Optimized` 指定時は固定 wheel が `execution_info["path"] == "Standard"`（`"reason": "unverified environment"`）へフォールバックするため、**Standard フォールバックを Optimized 合格に算入せず、`実Optimized` は「未検証（非適格ホスト）」として厳格に分離**した。

### PR #26 未変更プローブ 6 本の同一性確認

PR #26（`8184c51`）の独立プローブ群および過去の生証拠（`docs/qa/independent-control-p3-1-stage2/`）を 1 バイトも変更せず保持し、`static_and_tests.json` で全 6 本の SHA-256 完全一致を検証した。

| PR #26 独立プローブ | SHA-256（`8184c51` と完全一致） | 再実行結果（`aa53c50`） |
|---|---|---|
| `probe_a01_canonical_and_index.py` | `39d7ff8ecd66db105b183785522bff80c407be6c4f6dfeeeb2ec3bffd1e2ee90` | **PASS** (6/6) |
| `probe_a02_durability_and_ownership.py` | `7a832244cacdf824cfc202d83c13d6effd78ead31ae30ba2c2b1a1366a56a2ce` | **PASS** (5/5, 実 `ext4` + 実カーネル `tmpfs`) |
| `probe_a03_generations_and_transitions.py` | `3235b9a1cbcd99d559264195e178d3c1dd86448857f4d4d6139e228162474bec` | **PASS** (4/4) |
| `probe_a04_wheel_equivalence.py` | `09ee30ad62f7074a3528b1f443274ec253a9f20ecbc46ac714584ae2d8c7b379` | **PASS** (34,334 件・171,682 比較・不一致 0) |
| `probe_a05_memory_and_perf.py` | `9cc9e04ccb12ed70bc74033f849219ed87a4b6e52d082294217fa170b1653036` | **PASS** (交互 3 走 + 複数規模 + WS MAX) |
| `probe_a06_concurrency_and_leaks.py` | `7c7f52e20d6ae1987dda9895e6f28aa17d24259dcce17f46d5c0189b38676b0e` | **PASS** (5/5, 旧 F04 途中切断なし) |

---

## 1. F01〜F04 の独立閉鎖確認

### 1.1 PR #26 未変更反例の修正前後対照（`s2c.unmodified_pr26_before_vs_after`: PASS）

修正前 `8f5822c`（分離 worktree）での失敗と、修正後 `aa53c50` での成功を同一環境・同一プローブで対照確認した（生証拠：`docs/qa/independent-control-p3-1-stage2-closure/raw/closure_f01_f04.json`）。

| 旧所見 ID | PR #26 未変更反例 | 修正前 `8f5822c`（失敗対照） | 修正後 `aa53c50`（成功対照） | 閉鎖判定 |
|---|---|---|---|---|
| `CP3-S2-F01` | `a01_03_semantic_cross_kind_offset_swap` | `pass=False`（`POST /api/checkpoints` が `HTTP 200` で偽造行を保存し、復元が `HTTP 400`） | `pass=True`（読出し切断・`POST /api/checkpoints` `HTTP 409` で保存拒否） | **CLOSED** |
| `CP3-S2-F02` | `a01_05_clock_mapping_tamper_canonical_and_checkpoint` | `pass=False`（正本 JSONL に誤座標イベント `2` 件書込、`POST /api/checkpoints` が `HTTP 200`） | `pass=True`（正本 JSONL 汚染イベント `0` 件、`POST /api/checkpoints` `HTTP 409`） | **CLOSED** |
| `CP3-S2-F03` | `a02_03_pre_head_abort_prior_checkpoint_isolation` | `pass=False`（実 `ext4` で再起動後 `C1` 復元が `HTTP 409`、`tmpfs` のみ `200`） | `pass=True`（実 `ext4`・`tmpfs` 双方で再起動 healthy・`C1` 復元 `HTTP 200`） | **CLOSED** |
| `CP3-S2-F04` | `reader_slot_release_under_aborted_future_write_f04_diagnostic` | `aborted_mid_stream=True`（確定済み 128 行中 `0` 行で途中失敗） | `aborted_mid_stream=False`（後続書込 `ENOSPC` 後も確定済み `128/128` 行を完走） | **PARTIALLY CLOSED**（下記 `CP3-S2-F05` 参照） |

### 1.2 F01〜F04 根本原因・拡張反例マトリクス検証

1. **F01（`s2c.f01_expanded_closure_matrix`: PASS — CLOSED）**
   - `History.iterate`（`backend/nsad_control/history.py:512-529`）が正本セグメントヘッダの `records` 件数 `n` から `records` スロット領域 `[1, 1+n)` と `control` スロット領域 `[1+n, len-1)` を分離し、`type(slot) is int`（`bool`・浮動小数・文字列拒否）、`0 <= slot < length`、`i == stop - length + slot`、`seq == i`、および `records` の `kind in ("frame", "lost", "end")` / `control` の `origin == "control"` を検証することを確認。
   - 混在バッチ（`i=32, slot=32`）での `records -> control` 置換、`control -> records` 逆方向置換、同一バッチ内別位置置換、バッチ横断有効 SHA 置換、負の `slot=-1`、浮動小数 `0.0`、文字列 `"1"`、中間欠落、隣接順序逆転、確定端超過行追加の **全 10 変異**で `HistoryError` により即座に停止し、偽造レコードのクライアント漏洩 `0` 件、後続 `GET /api/session/records` `HTTP 409`、`POST /api/checkpoints` `HTTP 409`（公開チェックポイント `0` 件）を確認した。

2. **F02（`s2c.f02_expanded_closure_matrix`: PASS — CLOSED）**
   - `Clock`（`backend/nsad_control/history.py:97-173, 187, 218-221`）が SQLite 外のプロセスメモリ上にのみ保持する `Index.clock_key = os.urandom(32)` を用いて `(engine, idx, fid, t, row)` の HMAC-SHA256（`clock_proof`）を検証し、未確定バッチ座標を `Clock.pending` に隔離し、さらに `Clock.state()` で全確定プレフィックスの順序付き累積 SHA-256 を `clock_hash` と照合することを確認。
   - `fid`・`t`・`row`・`proof` ビット反転・非 `bytes` 化・行削除・**同一エンジン別座標からの有効 `proof` 転用**・**`core <-> phase2` エンジン間での有効 `proof` 転用**の全 8 変異、および未確定 `pending` 残存中の `Clock.state()` 呼出し拒否を検証。
   - 汚染された `clocks` 状態で前方シーク（`POST /api/session/seek` -> `HTTP 409`）および手動保存（`POST /api/checkpoints` -> `HTTP 409`）を実行しても、**正本 JSONL セグメントおよび `HEAD` は 1 バイトも変更されず（逆流イベント `0` 件、公開保存 `0` 件）**、`History.recover` による再構築後の全時計・累積 SHA-256 指紋が改ざん前と完全一致することを確認した。

3. **F03（`s2c.f03_expanded_closure_matrix`: PASS — CLOSED）**
   - `History.create` / `_publish_generation`（`backend/nsad_control/history.py:306-311, 333-354, 414-415`）が初回確定まで `.initial-history-<uuid>` に隔離し、`0.jsonl`・`HEAD`・世代ディレクトリ `fsync` 完了後にのみ `history-<uuid>` へ `os.replace` して親ディレクトリを `fsync` する順序に修正され、かつ `session.py:191` の `_storage_has_saved_history` が `.initial-history-*` を含めて `I-3`（発番記録欠損時の fail-closed 拒否）を維持していることを確認。
   - **実 `ext4` 上の `EIO` 4 境界**（`0.jsonl`・`HEAD.next`・rename 直前・rename 後親ディレクトリ `fsync`；rename 後親 `fsync` 失敗時は `PERSISTENCE_INDETERMINATE` で停止ラッチ）、**実 Linux カーネル容量制限 `tmpfs`（`1536 KiB`）での `ENOSPC`**（未公開ヘッドレス `history-*` 数 `0`）、**子プロセス `SIGKILL` 5 境界**（`0.jsonl` `fsync` 前・`HEAD` 前・公開 rename 前・公開 rename 後親 `fsync` 前・確定直後）のすべてで、再起動後 `healthy=True` かつ既存確定保存 `C1` の一覧・別プロセス復元（`HTTP 200`）が成立することを確認。
   - 同時に、公開済み `history-*` 世代の真の破損（`HEAD` 欠損・`HEAD` 封印改ざん・`0.jsonl` 末尾切断）は黙殺せず確実に `STORAGE_IO_ERROR` で停止することを確認した。

4. **F04（`s2c.f04_expanded_closure_matrix`: FAIL — PARTIALLY CLOSED / 新規 Major `CP3-S2-F05`）**
   - `History.failed` と `History.read_failed` の分離（`history.py:262, 283-285, 495`）により、**「後続書込障害後も既存 pin の確定済み接頭辞（128/128 行）を完全読出し可能」** かつ **「`History.commit` 書込障害停止後の新規 HTTP/直接 pin 拒否（`HTTP 409`）」**、および **`0.jsonl` / `offsets` / `events` 破損時の既存 pin 即時停止**、**pin・FD・読出し枠の残留ゼロ**は達成された。
   - しかし、F04 の閉鎖要件である **「正本・索引に破損がある場合は既存 pin も適切に停止」** および **「停止後の新規 pin 拒否」** を派生索引全 3 テーブル（`offsets`, `events`, `clocks`）および保存停止経路に対して網羅検証した結果、以下の残存 Major 所見 **`CP3-S2-F05`** が検出された。

---

### 1.3 検出所見一覧（`CP3-S2-F05`, `CP3-S2-F06`）

#### Finding `CP3-S2-F05`（Major — Stage 3 移行ブロッカー）

| 項目 | 内容 |
|---|---|
| **Finding ID** | `CP3-S2-F05` |
| **致命度** | **Major** |
| **対応する不変条件** | `I-14`（Fail Closed）、`I-18`（Canonical Split History & Derived Index）、`I-20`（Generation Pinning & Bounded Concurrent Read）、`I-22`（Fail-Closed Index & Persistence Boundary） |
| **対象ファイル・行** | `backend/nsad_control/history.py:130-173, 261-266, 493-496`、`backend/nsad_control/runner.py:375-388`、`backend/nsad_control/app.py:199-205, 305` |
| **再現手順** | `PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_f01_f04.py --work-dir /tmp/closure_f01_f04 --pre-worktree <8f5822c_worktree> --after-raw-dir docs/qa/independent-control-p3-1-stage2-closure/raw --output /tmp/f01_f04.json`（ケース `f04_expanded_closure_matrix`） |
| **期待値** | (1) 同一 `Index.db` 内の派生索引（`offsets`・`events` と同じ SQLite 接続上の `clocks` を含む）で破損・改ざん（`HistoryError` / `sqlite3.Error`）が検出された場合、`History.read_failed = History.failed = True` がラッチされ、進行中の既存 pin も直ちに停止する。<br>(2) `POST /api/checkpoints` における `STORAGE_IO_ERROR` または `PERSISTENCE_INDETERMINATE` 等でサーバーが安全停止（`runner.revisions.healthy == False`）に移行した後は、新規の `GET /api/session/records`・`GET /api/export/records.jsonl`・直接 `snapshot()` の新規 pin が `HTTP 409`（または `HistoryError`）で拒否される。 |
| **実測値** | 1. **`clocks` 索引破損 × `POST /api/checkpoints`（`Clock.state()` 検出）**: `POST /api/checkpoints` は `HTTP 409` を返し `revision_healthy=False` (`STORAGE_IO_ERROR`) となったが、`history.read_failed=False`・`history.failed=False`・`session.history_failed=False` のまま更新されず、**進行中の既存 pin は停止せず残り `99` 行すべてを返却**し、さらに**停止後の新規 `GET /api/session/records` が `HTTP 200`・新規 `GET /api/export/records.jsonl` も `HTTP 200` で受理**された。<br>2. **`clocks` 索引破損 × 前方 `POST /api/session/seek`（`Clock.coordinate()` 検出）**: `session.history_failed=True` により新規 HTTP 読出しは `409` になったものの、`history.read_failed=False`・`history.failed=False` のため、**既存 pin は停止せず残り `99` 行を完走（`existing_pin_stopped=False`）**し、直接 `history.records.snapshot()` も拒否されなかった（`new_direct_snapshot_refused=False`）。<br>3. **手動保存コミット時の `PERSISTENCE_INDETERMINATE` 停止後**: `POST /api/checkpoints` が `HTTP 409` で `revision_status="PERSISTENCE_INDETERMINATE"`（`revision_healthy=False`）にラッチされた後も、`Runner.save_checkpoint` が `session.history_failed` を立てず `app.py:readable()` が `runner.revisions.healthy` を検査しないため、**停止後の新規 `GET /api/session/records` および `GET /api/export/records.jsonl` がともに `HTTP 200` で新規 pin を開始**した。 |
| **根本原因** | (a) `Clock` は `History.index` と同じ `sqlite3.Connection` (`Index.db`) 上に同居しているが、`History` への障害通知コールバックを持たないため、`Clock.coordinate` / `Clock.state` が破損を検出して `HistoryError` を送出しても `History._fail_read` が呼ばれない。<br>(b) `app.py:readable()`（`199-205` 行）および `/ws`（`305` 行）は `session.readable`（`not self.history_failed and not self.history.failed`）のみを検査し、`runner.revisions.healthy`（`Runner.save_checkpoint` でラッチされる停止状態）を検査していない。 |
| **修正の必要性** | **必須（Major）** — F04 閉鎖要件（「停止後の新規 pin 拒否」「正本・索引に破損がある場合は既存 pin も適切に停止」）に直接違反する。 |
| **Stage 3 への影響** | Stage 3 で追加される `/api/v2` ページング読出しおよび `/ws/v2` ストリームは同じ `readable()` ゲート・`Log.snapshot()`・共有 `Index.db` 上に構築されるため、Stage 3 着手前に読出し停止ラッチと HTTP/WS 読出し入場ゲートを一元化する必要がある。 |

#### Finding `CP3-S2-F06`（Minor — 推奨改善）

| 項目 | 内容 |
|---|---|
| **Finding ID** | `CP3-S2-F06` |
| **致命度** | **Minor** |
| **対応する不変条件** | `I-20`（Generation Pinning & Bounded Concurrent Read） |
| **対象ファイル・行** | `backend/nsad_control/history.py:130-139, 152-173, 194-204` |
| **再現手順** | `PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_a06_investigation.py --work-dir /tmp/a06_inv --pre-worktree <8f5822c_worktree> --output /tmp/a06_inv.json`（`regime4_shared_sqlite_clock_vs_readers`） |
| **期待値** | 同一 `sqlite3.Connection`（`check_same_thread=False`）を HTTP/EXPORT ワーカーと共有する `Index.offset`・`Index.add`・`History.events` と同様、`Clock.coordinate` および `Clock.state` も `with self.index.lock:`（または `Clock` に渡した同一 `threading.Lock`）で直列化する。 |
| **実測値** | `Clock` のみロックを取得せずに `self.db.execute(...)` を実行している。現行 CPython 環境では `sqlite3.threadsafety == 3`（Serialized）のため 4 並列読出しスレッド + 200 回連続 `Clock.locate`/`Clock.state` 負荷で実行時エラーは `0` 件だったが、ロック規約が `Index` と `Clock` で非対称になっている。 |
| **修正の必要性** | 任意（Minor、`CP3-S2-F05` 修正時に `Clock` へ `Index` 参照またはロック・障害フックを渡す形で同時に解消可能）。 |
| **Stage 3 への影響** | Stage 3 で `/api/v2` の並行クエリ頻度が増加する前にロック境界を統一しておくことが望ましい。 |

---

## 2. A06 非決定的失敗の独立調査（`s2c.a06_nondeterminism_investigation`: PASS）

開発者報告（`docs/qa/control-p3-1/stage2-closure.md`）で「高負荷並走時の `probe_a06` 急切断ループ（584 行または 568 行）に非決定的失敗が残る」と記載された現象について、タイムアウトや合格基準を一切緩和せず、7 項目の失敗時独立計測と同期バリアを用いて原因を完全に特定した（生証拠：`docs/qa/independent-control-p3-1-stage2-closure/raw/closure_a06_investigation.json`）。

### 2.1 通常負荷と高負荷の分離・修正前後比較

| 条件 | 修正前 `8f5822c` | 修正後 `aa53c50` | 残留資源（`readers` / FD / サーバー例外） |
|---|---|---|---|
| **Regime 1: 通常負荷**（未変更ループ×3 走） | **3/3 完走**（`429` 発生 0 回、`lag p99 <= 19.8 ms`） | **3/3 完走**（`429` 発生 0 回、`lag p99 <= 21.7 ms`） | `readers=0`, `fd_delta=0`, 例外 `0` |
| **Regime 2: 高負荷並走**（4 CPU ワーカー並走・スロット未同期） | Trial 4 で **584 行相当の `HTTP 429` 発生**（急切断 10 回直後の cancel ループ初回） | Trial 4 で **568 行相当の `HTTP 429` 発生**（急切断ループ `iter 6`） | 失敗後 `20.1〜21.8 ms` で **`readers=0` に自然減衰**、`fd_delta=0`, 例外 `0` |
| **Regime 3a: 同期バリア決定的再現**（teardown に 4 接続保持） | 5 件目 TCP が **`HTTP/1.1 429`**（568 行）、ASGI が **`status=429, chunks=1, p_ev=False`**（584 行）を **100% 再現** | 同左（**100% 決定的再現**）、バリア解放後 `readers=0`・次リクエスト `HTTP 200` | `readers=0`, 例外 `0` |
| **Regime 3b: 高負荷 + スロット解放同期**（同一 4 CPU ワーカー負荷下で `readers < 4` を確認して次接続） | **完走**（急切断 `20/20` + キャンセル `10/10` + 例外 `10/10` 全 `HTTP 200`） | **完走**（急切断 `20/20` + キャンセル `10/10` + 例外 `10/10` 全 `HTTP 200`） | `readers=0`, `fd_delta <= 0`, 例外 `0` |

### 2.2 高負荷失敗時に捕捉した 7 項目の独立計測証拠

Regime 2 で実際に捕捉した修正後 `aa53c50`（568 行パターン）および修正前 `8f5822c`（584 行パターン）の失敗瞬間テレメトリは以下のとおりである。

| 計測項目 | `aa53c50` 高負荷失敗時（568 行パターン, `iter 6`） | `8f5822c` 高負荷失敗時（584 行パターン, cancel `iter 0`） |
|---|---|---|
| **1. HTTP ステータス・応答本文** | `HTTP/1.1 429 Too Many Requests` / `{"detail":"history reader limit"}` | `HTTP 429` / `{"detail":"history reader limit"}`（`body_chunks_received=1 < 5` のため `p_ev` 未設定） |
| **2. 接続・切断・キャンセル順序** | `t=9513.52 ms` に `iter 5` が `client_closed` した後、先行 `sid 3,4,5,6` の `server_http_exit` が完了する前の `t=9514.64 ms`（`+1.12 ms` 後）に `iter 6` が接続し、`sid 7` が `readers_before=4` で入場 | 急切断 `iter 6,7,8,9`（`sid 7,8,9,10`）が `t=9843.27 ms` に `client_closed` した直後、`readers=4` が残存したまま直後の `asgi_streaming_get(..., pause_after_body_chunks=5)` が開始 |
| **3. `readers`・pin・FD・cursor 状態** | 失敗瞬間 `runner.readers == 4`、`history_pin_alive=True`、`open_fds=26`（ベースライン `26`）、失敗後 `21.84 ms` で `runner.readers == 0` に完全解放 | 失敗瞬間 `runner.readers == 4`、`open_fds=26`（ベースライン `26`）、失敗後 `20.13 ms` で `runner.readers == 0` に完全解放 |
| **4. SQLite ワーカー状態・待機時間** | `sqlite_in_transaction=False`、`active_offset_workers=3`（上限 4 以内）、失敗試行の `index.lock` 最大待機 `0.028 ms`（全体最大 `44.65 ms`）、`engine_executor_queue_size=0` | `peak_concurrent_offset_workers=3`、`index.lock` `p99` 待機 `0.069 ms`、`sqlite_query_ms_max=33.50 ms` |
| **5. CPU 負荷・スケジューリング遅延** | `loadavg=(4.775, 2.686, 1.562)`（2 vCPU 比 2.4 倍過負荷）、イベントループ遅延 `p50=3.06 ms` / `p99=29.19 ms` / **`max=438.39 ms`** | イベントループ遅延 `p50=3.19 ms` / `p99=31.71 ms`（過負荷による teardown スケジューリング遅延） |
| **6. サーバーログ・例外** | 未処理サーバー例外 **`0` 件**（`server_logs_and_exceptions=[]`） | 未処理サーバー例外 **`0` 件** |
| **7. 失敗直前・直後の公開記述子** | 直前・直後とも `revision_healthy=True` (`HEALTHY`), `storage_owned=True`, `playing=False`, `rev=0`, `next_row=None` で無変化 | `revision_healthy=True` (`HEALTHY`), `storage_owned=True`, `playing=False`, `rev=0`, `next_row=None` で無変化 |

### 2.3 原因の切り分け結論

1. **`480f8e9` の新規回帰ではない**: `app.py`（`HistoryResponse`）は `8f5822c` から無変更であり、`8f5822c` と `aa53c50` の双方で同一メカニズムにより発生する。
2. **サーバーのリークやデッドロックではない**: 失敗時の応答は `500` やハングではなく、`HistoryResponse` の設計どおりの 4 枠同時読出し上限による **`HTTP 429`（`{"detail":"history reader limit"}`）** であり、約 `20〜22 ms` 以内に全 4 枠の `finally: runner.readers -= 1` が完走して `readers == 0` に戻る。
3. **試験側の時間依存仮定（クライアント `close()` とサーバー非同期 teardown の競合）**:
   - `probe_a06` の急切断ループ（`561-585` 行）は、クライアント側で `s_abrupt.close()` を呼んだ直後（約 `1 ms` 後）、サーバー側の非同期解放経路（loopback TCP `RST` 配送 -> Uvicorn/Starlette `listen_for_disconnect` -> AnyIO ワーカースレッド `to_thread.run_sync(_next)` 復帰 -> `HistoryResponse.__call__` の `finally: runner.readers -= 1`）を待たずに次の TCP 接続を発行している。
   - 高負荷時にはこのサーバー側 teardown に `15〜40 ms` を要するため、先行 4 本の切断済みストリームが同時に teardown 中（`runner.readers == 4`）となって 5 本目が正当に `HTTP 429` を受け取る：
     - 急切断ループ内（`iter 4..9`）で起きると **568 行** `assert hdr.startswith(b"HTTP/1.1 200")` が失敗する。
     - 急切断 10 回完了直後のキャンセルループ初回（`iter 0`, 575 行）で起きると、`HTTP 429` は本文チャンクが `1` 個（`< pause_after_body_chunks=5`）のため `p_ev` がセットされないままストリームが終了し、**584 行** `await asyncio.wait_for(p_ev.wait(), timeout=10.0)` が 10 秒後に `TimeoutError` となる。

---

## 3. 非回帰・局所性能評価

### 3.1 固定 wheel・全 29 基準ゲートの再評価

- **固定 wheel 同一性**: `vendor/wheels/lambda3_detector-0.1.1-py3-none-any.whl` および `.venv` インストール済み 84 ファイルすべてが固定 SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（NSAD `cc892877e63a3080b7bddf575c0b965f155cbbb3`）と完全一致。
- **既存テストスイート**: バックエンド `235 passed, 0 failed`（既存 218 件 + 新規 `test_stage2_closure.py` 17 件）、`ruff` エラー `0`、フロントエンド `7 passed`、`vite build` 成功。
- **CP3-S2-A04（`aa53c50` 全件再実行）**: Alibaba `m_384` の正本全 `34,334` レコード（評価 `34,333` 行 + 終端 `flush` `1` 件）について、独立逐次オラクルとの厳密構造比較 **`171,682` 項目（浮動小数許容誤差 `0.0`）で不一致 `0`**、行 `17,166` 手動保存からの別プロセス冷間復元後の全 `34,334` レコードも **不一致 `0`**、既存 PR #2 固定投影 **`314,603` 比較も不一致 `0`**。
- **CP3-S2-A05（`P2 main` `cf7c224` 対 `Stage 2` `aa53c50` 交互 3 走中央値、実 `ext4`）**:

| 指標（Alibaba `m_384` 34,333 行 + 終端 1 件, 交互 3 走中央値） | P2 `main` (`cf7c224`) | Stage 2 修正後 (`aa53c50`) | 差分 / 評価 |
|---|---:|---:|---|
| 直接処理 終端 RSS (`VmRSS`) | `555,952 kB` | **`298,496 kB`** | **`-257,456 kB` (`-46.3%`)** |
| 直接処理 ピーク RSS (`VmHWM`) | `559,708 kB` | **`387,188 kB`** | **`-172,520 kB` (`-30.8%`)** |
| 10,000 行〜終端の RSS 増加傾き | `10,394.0 B/row` | **`2,451.8 B/row`** | **`-76.4%`**（Stage 2 索引成長分のみ） |
| 直接処理スループット | `153.56 rows/s` | **`173.10 rows/s`** | **`+12.7%`** |
| WS 付き `MAX` 終端 RSS (`VmRSS`) | `534,768 kB` | **`279,644 kB`** | **`-255,124 kB` (`-47.7%`)** |
| WS 付き `MAX` スループット | `133.44 rows/s` | **`136.70 rows/s`** | **`+2.4%`** |
| `auto` 保存 時計参照部 (`adapter.json`) | `1,590,788 B` | **`277 B`** | `O(N) -> O(1)`（固定 host 部は `1,625,888 B`） |
| 行 `17,166` 旧互換手動保存時間 / サイズ | `2.048 s` / `49.02 MB` | `4.033 s` / `49.02 MB` | Stage 4 でストリーミング有界形式へ移行予定 |
| SQLite 消失時の冷間 `History.recover`（34,334 件） | N/A | **`4.615 s`** | 68,385 座標の HMAC 再計算を含め約 4.6 秒 |

### 3.2 F02 HMAC 追加による局所性能・容量コスト測定（`s2c.f02_hmac_local_perf_and_storage`: PASS）

実 `ext4` 上で `8f5822c`（HMAC なし）と `aa53c50`（32 B HMAC-SHA256 `proof` 付き）を交互に各 3 走測定した結果（総時計座標数 `68,385` = Core `34,296` + Phase 2 `34,089`、生証拠：`docs/qa/independent-control-p3-1-stage2-closure/raw/closure_hmac_perf.json`）：

| 測定項目（交互 3 走中央値） | 修正前 `8f5822c` | 修正後 `aa53c50` | HMAC 追加差分 |
|---|---:|---:|---|
| `clocks` 単体 SQLite 容量（68,385 座標） | `3,514,368 B` (`51.391 B/coord`) | `5,828,608 B` (`85.232 B/coord`) | **`+2,314,240 B` (`+33.841 B/coord`)**（32 B `BLOB` + B-tree 1.84 B） |
| `Index.db` 全体容量（`offsets`+`events`+`clocks`） | `7,335,936 B` (`7.00 MiB`) | `9,650,176 B` (`9.20 MiB`) | **`+2.21 MiB`**（34,334 行時点） |
| 単発ランダム照会 `Clock.locate`（10,000 回） | `p50 = 21.504 µs` / `p99 = 65.053 µs` | **`p50 = 19.184 µs`** / `p99 = 71.608 µs` | `p50` 劣化なし（`hmac.compare_digest` は数 µs 以下） |
| 単発逐次照会 `Clock.locate`（10,000 回） | `p50 = 20.507 µs` | **`p50 = 17.468 µs`** | 劣化なし |
| `Index.add` 索引投入時間（34,334 レコード） | `1,183.0 ms` (`17.30 µs/coord`) | `1,926.3 ms` (`28.17 µs/coord`) | `+743.3 ms` / 34,334 行（**`+10.87 µs/coord`**） |
| 実 `m_384` `Session.advance`（4,096 行 E2E） | `181.39 rows/s` | **`179.54 rows/s`** | **`-1.0%`**（NSAD 推論時間に対して軽微） |
| `auto` 保存参照取得 `Index.reference()` | `1.935 µs` | **`1.902 µs`** | **`O(1)` 維持**（実 `m_384` `_save_auto`: `225.5 ms -> 216.9 ms`） |
| 手動保存 `Clock.state()` 全件検証（68,385 座標） | `216.3 ms` | **`358.6 ms`** | **`+142.3 ms`**（実 `m_384` 4,096 行手動保存: `1,082.3 ms -> 1,092.3 ms`, `+0.9%`） |

---

## 4. 監査器の自己検証・保全証拠・未実施境界

### 4.1 動的判定集計器と自己検証試験（計 111 件 PASS）

- **PR #26 集計器と 50 件の自己検証試験の無変更維持**: `audit/control-p3-1-stage2/summarize.py` および `test_stage2_summarizer.py`（50 件）を無変更で実行し全件 PASS を確認。
- **閉鎖監査集計器（36 必須ゲート）と 61 件の自己検証試験**: `audit/control-p3-1-stage2-closure/summarize.py` および `test_closure_summarizer.py`（61 件）を追加し、計 **`111 passed`** を確認：
  1. 実生証拠に対する `NO-GO`（終了コード `1`、`CP3-S2-F05` 検出）の検証。
  2. 健全対照フィクスチャに対する `GO`（終了コード `0`）の検証。
  3. **基準 29 ゲート + 追加閉鎖 7 ゲート = 全 36 必須ゲートすべてに対する単一失敗注入変異試験**（いずれか 1 ゲートでも失敗すると必ず `GO -> NO-GO`・終了コード `1` に反転）。
  4. `closure_a06_investigation.json` の `timeouts_or_thresholds_relaxed=True` 注入時の `NO-GO` 拒否。
  5. 全 10 生 JSON ファイル個別の欠損・破損 JSON・非オブジェクト型・型混乱（`"true"` / `1` / `true` の `int` 混入）・`all_passed` ヘッダ矛盾に対する `NO-GO` / `INDETERMINATE`（非ゼロ終了コード `1` または `2`）否定試験。
  6. `--require-route Optimized` 指定時に非適格 Xeon 環境を `GO` にせず `INDETERMINATE`（終了コード `2`）とすることの検証。
  7. `audit/control-p3-1-stage2-closure/README.md` 内の全 CLI 再現コマンドと実装 `argparse` パーサの整合検証。

### 4.2 過去の失敗証拠および再測定前生出力の保全

1. PR #26 の全失敗生証拠（`docs/qa/independent-control-p3-1-stage2/`）は一切削除・上書きせず保持。
2. 閉鎖プローブ `probe_closure_f01_f04.py` の初回実行時に、プローブ側のバグ（混在バッチでない `i=1` での `control` 置換、`/bin/sh` の `pipefail` 非対応、`SIGKILL` 子プロセスの `rev=0` 等）で途中失敗した際の再測定前生出力も削除せず、`docs/qa/independent-control-p3-1-stage2-closure/raw/pre_probe_fix_closure_f01_f04.json` としてそのまま保全した（この初回実行時点で既に `f04_expanded_closure_matrix` が製品側の `CP3-S2-F05` を検出していたことも確認可能）。

### 4.3 未実施事項・後続 Stage 境界

- **未実施事項（承認範囲から除外）**:
  1. **`実Optimized` 実行経路での独立検証**: 監査ホスト（`Intel Xeon @ 2.30GHz`）が非適格のため未検証（Standard フォールバック非算入）。
  2. **実機物理電源断および仮想ブロックデバイス揮発キャッシュ消失試験**: VM コンテナ権限境界（`loop`/`dm-flakey` 非許可）のため未実施。`SIGKILL` 試験は物理電源断耐久性の証明として扱わない。
  3. **`ext4` / 実カーネル `tmpfs` 以外のファイルシステム（XFS, Btrfs, NFS 等）**: 未実施。
- **後続 Stage の既定課題（今回の `NO-GO` 理由には含めない）**:
  - **Stage 3**: `/api/v2` カーソルページング、`/ws/v2` 有界テール同期、`operation_id` 付き制御操作の冪等再送排除（必須引継ぎ `CP3-S3-H01`, `CP3-S3-H02`）、React UI 有界化。
  - **Stage 4**: 手動チェックポイント `timeline.jsonl` のストリーミング/分割有界保存形式への移行。
  - **Stage 5**: 100 万行定常耐久試験および正式性能ゲート統合受入。

---

## 5. 再監査に向けた閉鎖条件

`CP3-S2-F05` について以下の 2 点を満たす最小修正が行われれば、差分限定の再閉鎖確認で Stage 3 移行判定を完了できる。

1. `Clock`（`clocks` テーブル）での索引破損・不整合（`HistoryError` / `sqlite3.Error`）検出時にも、`offsets`・`events` と同様に親 `History` の読出し障害ラッチ（`read_failed = True`, `failed = True`）を作動させ、進行中の既存 pin を直ちに停止させるとともに直接 `snapshot()` の新規 pin も拒否すること（併せて `CP3-S2-F06` として `Clock` の SQLite クエリも `Index.lock` で直列化することが望ましい）。
2. `Runner.save_checkpoint` 等で永続化・索引障害によりサーバーが安全停止（`runner.revisions.healthy == False`）へ移行した後、`app.py` の `readable()`（HTTP 履歴・EXPORT）および `/ws` 入場ゲートが新規読出し pin を確実に `HTTP 409`（WS は `1013` / 拒否）で閉鎖すること。
