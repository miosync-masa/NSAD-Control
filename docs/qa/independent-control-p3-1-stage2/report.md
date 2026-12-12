# Control-P3.1 Stage 2 独立受入監査報告書

- **監査ID**: `independent-control-p3-1-stage2-20261212`
- **監査担当**: Carbon（独立QA）
- **実装担当**: Codex
- **対象リポジトリ**: `miosync-masa/NSAD-Control`
- **監査対象**: Draft PR #24（ブランチ `design/control-p3-1-bounded-history`）
- **基準 `main`**: `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71`
- **監査対象 HEAD**: `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`
- **製品実装コミット**: `b5a3cc2021a3b11046ddbff7f6ed19bf5105cc61`
- **凍結 NSAD ソースコミット**: `cc892877e63a3080b7bddf575c0b965f155cbbb3`
- **固定 wheel SHA-256**: `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（インストール済み 84 ファイル全件ハッシュ一致）

---

## 1. 総合判定

- **総合判定**: **`NO-GO`**（`summarize.py` 実測導出・終了コード `1`）
- **Stage 3 移行可否**: **不可（Major 3 件の修正および差分限定再監査が必要）**
- **必須監査ゲート集計**: 全 **29** ゲート中 **26 合格 / 3 不合格 / 0 判定不能**
- **検出所見**: **Critical 0 件 / Major 3 件（`CP3-S2-F01`〜`CP3-S2-F03`）/ Minor 1 件（`CP3-S2-F04`）**

### 判定要旨

Control-P3.1 Stage 2 の中心目標である **固定 NSAD wheel との完全数値等価性（`CP3-S2-A04`）**、**通常運転時の有界メモリ化と `auto` 時計参照縮小（`CP3-S2-A05`）**、**世代切替・巻戻し時の P2 等価性（`CP3-S2-A03`）**、および **4 読出し枠上限・世代 pin・資源解放（`CP3-S2-A06`）** はすべて独立検証に合格した。特に Alibaba `m_384`（34,333 入力行 + 終端 1 件 = 34,334 正本レコード）では、独立逐次オラクル **171,682 構造比較（許容誤差 `0.0`）**、行 17,166 別プロセス冷間復元後の全 34,334 レコード比較、既存固定投影 **314,603 比較** のいずれにおいても不一致 **0** を確認し、WebSocket 付き `MAX` 再生でのサーバー終端 RSS は P2 `main` 中央値 `532,832 kB` から Stage 2 中央値 `276,784 kB`（`-48.1%`）へ半減した。

一方、Stage 2 の根幹契約である **「分割 JSONL を永続正本とし、SQLite は破棄・再構築可能な派生索引である（`I-18` / `I-22`）」** および **「未確定世代の失敗が既存の確定保存を破壊・封鎖しない（`I-10` / `I-13` / `I-15`）」** に対して、以下の **Major 3 件** を実 `ext4` および実 Linux カーネル容量制限 `tmpfs` 上で独立再現した。

1. **`CP3-S2-F01`（Major）**: `History.iterate` がセグメント `sha256` と番号 `i` のみを照合し、`records` スロット境界（`0 <= slot < header["n"]`）およびスキーマ種別を検査しないため、派生 SQLite `offsets` の異種別置換（同一 `row` 値を持つ `control` エントリへの置換）を検出できず、制御ログを観測レコードとして HTTP 200 返却し、さらに復元不能（HTTP 400）な手動チェックポイントを封印・公開台帳へ掲載する。
2. **`CP3-S2-F02`（Major）**: エピソード・遡及診断の時計逆引き（`Clock.locate`）および手動チェックポイント生成（`Clock.state`）が派生 SQLite `clocks` テーブルを正本照合なしで信頼するため、派生 SQLite `clocks` の改変が **HMAC 封印付きの永続正本 JSONL セグメントへ偽座標として恒久書込み**（`History.recover` 後も残存）され、同時に復元不能（HTTP 400）な手動チェックポイントが公開される。
3. **`CP3-S2-F03`（Major）**: `History.create` が初回 `0.jsonl`・`HEAD` 確定より前に公開世代パターン `sessions/<id>/history-<uuid>` でディレクトリを作成するため、初回コミット前の `ABORTED` 障害（実カーネル `ENOSPC` / `EIO`）発生後に容量を解放して再起動すると、`Runner.__init__` の `inspect_histories` が `STORAGE_IO_ERROR`（`ambiguous history without a committed frontier`）で安全停止をラッチし、**障害前に確定済みだった全チェックポイントを空一覧 `[]` に隠蔽して復元を HTTP 409 で恒久拒否する**。

上記 3 件はいずれも局所的かつ明確な境界修正で解消可能であり、解消後の差分再監査により Stage 3 へ安全に移行できる。

---

## 2. 監査環境・凍結資産・実行経路

| 項目 | 実測・検証値 |
|---|---|
| OS / カーネル | `Linux-6.18.65-x86_64-with-glibc2.39`（Ubuntu 24.04 環境） |
| CPU / コア数 | `Intel(R) Xeon(R) CPU @ 2.30GHz`（Haswell, 2 vCPU） |
| Python / Node | Python `3.13.18` / Node.js `22.x` |
| 主要数値ライブラリ | `numpy 2.5.5`, `scipy 1.18.1`, `scikit-learn 1.9.1`, `numba 0.68.1`, `llvmlite 0.50.0` |
| 実証ファイルシステム | 実 `ext4`（`/dev/vda` マウント `/var/lib/disk-mounts`）および `unshare -Ur -m` 実カーネル容量制限 `tmpfs`（32 MiB） |
| BLAS スレッド固定 | `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1` |
| 固定 wheel 来歴 | `vendor/nsad/lambda3_detector-0.1.1-py3-none-any.whl` SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`、PEP 610 `direct_url.json` 一致、`RECORD` 全 **84/84** ファイルハッシュ一致 |
| 凍結境界ゼロ差分 | `vendor/`, `deploy/`, `backend/nsad_control/{provenance,scenarios,preprocess}.py`, 既存独立監査資産（`docs/qa/independent-control-{p1-1,p2}`, `audit/control-{p1-1,p2}`）すべて `cf7c224..8f5822c` 差分 **0** |
| 研究コード非混入 | `backend/nsad_control/*.py` 全 17 ファイルに `experiments` / `alibaba_stage` / `p1b_` / `tests.` の実行時 import **0 件** |
| 既存試験非回帰 | バックエンド `pytest`: **218 passed / 0 failed**、`ruff`: **0 errors**、フロントエンド `npm test`: **7 passed**、`npm run build`: **成功（終了コード 0）** |
| 実行経路判定 | **`Standard` 実行・確認済み**。`NSAD_GATE1_PATH=Optimized` 指定時も `engine.execution_info` は `{"path": "Standard", "reason": "unverified environment"}` へフォールバックするため、当監査ホストは **実 `Optimized` 非適格**（フォールバックを `Optimized` 合格に算入せず、**未検証** として分離記録） |

---

## 3. 検出所見一覧（Findings）

### `CP3-S2-F01` — 派生 SQLite `offsets` の異種別行置換に対する意味的未検出と復元不能保存の公開

- **Finding ID**: `CP3-S2-F01`
- **致命度**: **Major**
- **対応する不変条件**: `I-8`（受理チェックポイントと正規位置状態の一致）、`I-12`（Checkpoint Integrity）、`I-18`（分割 JSONL 正本・派生 SQLite 非信頼）、`I-22`（索引・正本不整合時の拒否）
- **対象ファイル・行**:
  - `backend/nsad_control/history.py:441-448`（`History.iterate`）
  - `backend/nsad_control/session.py:997-1009`（`Session.save_checkpoint`）
- **再現手順**:
  ```bash
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONPATH=backend \
    .venv/bin/python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py \
    --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a01 \
    --output /tmp/a01.json
  ```
  （ケース `a01_03_semantic_cross_kind_offset_swap`：行 0 の `session_started` または行 64 の `pause` 制御バッチは正規のセグメント SHA-256 を持ち、かつ制御エントリ自身が `"row": 0` / `"row": 64` フィールドを持つ。派生 SQLite `offsets` の `('records', 0)`・`('records', 64)` を当該制御バッチ `(batch, slot=0, sha)` に置換して読出しおよび手動保存を実行。）
- **期待値と実測値**:
  - **期待値**: `History.iterate("records", ...)` が `0 <= slot < header["n"]`（`control` では `0 <= slot < len(lines) - 1 - header["n"]`）およびエントリ種別（観測レコードの `"kind"` 対 制御ログの `"origin": "control"`）を検査し、HTTP 409 `STORAGE_IO_ERROR` で読出しと手動保存公開を拒否する。
  - **実測値**: セグメント `sha256` が正規値と一致し、かつ `offset + slot = 1 + 0 = 1`（`header["n"] == 0` の制御専用セグメントの 1 行目）で `entry["row"] == i` も成立するため検査を素通りした。結果として `GET /api/session/records` が `{"type": "session_started", "origin": "control", "row": 0, ...}` を観測レコードとして **HTTP 200** で返却し、`POST /api/checkpoints` も **HTTP 200** で汚染 `timeline.jsonl` を HMAC 封印して公開一覧に掲載した。直後の `POST /api/checkpoints/{id}/restore` は **HTTP 400**（`"timeline row 0 is out of order"`）で復元不能となった。
- **修正の必要性**: **必須（Stage 3 移行条件）**
- **Stage 3 への影響**: Stage 3 の `/api/v2` ページング API・`EXPORT`・手動保存はすべて `History.iterate` を基盤とするため、セグメントハッシュ検査だけでは防げない意味上の種別境界違反を `History.iterate` で遮断する必要がある。

---

### `CP3-S2-F02` — 派生 SQLite `clocks` 無検証参照による永続正本 JSONL の恒久汚染および復元不能保存の公開

- **Finding ID**: `CP3-S2-F02`
- **致命度**: **Major**
- **対応する不変条件**: `I-1`（有効観測時計と入力行の単調整合）、`I-8`、`I-12`、`I-18`（分割 JSONL 正本・SQLite 破棄再構築可能性）、`I-22`
- **対象ファイル・行**:
  - `backend/nsad_control/history.py:88-133`（`Axis.__getitem__`, `Clock.locate`, `Clock.state`）
  - `backend/nsad_control/session.py:996-1009`（`Session.save_checkpoint`）
- **再現手順**:
  `probe_a01_canonical_and_index.py` のケース `a01_05_clock_mapping_tamper_canonical_and_checkpoint` を実行。行 10 まで進めた後、派生 SQLite `clocks` テーブルの座標を `fid=888888, t=888888.0, r=888888` に改変し、スパイク終了区間（行 10→64）へ進めてエピソード・判断・遡及イベントを発火させ、続いて手動保存と `History.recover` 再構築を実施。
- **期待値と実測値**:
  - **期待値**: 派生 SQLite `clocks` が正本 JSONL（または進行中の `clock_hash` / 単調範囲 `0 <= r < next_row` および対応セグメント行）と矛盾した場合、`Clock.locate` / `Clock.state` が `RevisionStateError("STORAGE_IO_ERROR", ...)` で停止し、永続正本 JSONL への書込みとチェックポイント公開を阻止する。
  - **実測値**:
    1. `Clock.locate` が SQLite `clocks` の偽値をそのままイベント辞書へ埋め込み、`History.commit` がそれを **正規セグメント `{N}.jsonl` および HMAC 封印済み `HEAD` として永続化**した。SQLite を破棄して `History.recover` で正本からクリーン再構築した後も、永続正本 JSONL 内に `start.row = 888888 > end.row = 26` の時計逆転を持つ汚染イベントが **10 件** 恒久残存した。
    2. `POST /api/checkpoints` が `Clock.state()` から偽座標入りの `adapter.json` を生成して **HTTP 200** で公開し、復元時に **HTTP 400**（`"core valid clock entry 1 does not map to its timeline frame"`）で失敗した。
- **修正の必要性**: **必須（Stage 3 移行条件）**
- **Stage 3 への影響**: 派生索引の破損が永続正本 JSONL と公開チェックポイントへ逆流するため、「SQLite は破棄・再構築可能な派生索引である」という Stage 2〜5 全体の前提を損なう。

---

### `CP3-S2-F03` — 初回 `HEAD` 確定前 `ABORTED` 障害による再起動後の安全停止ラッチと既存確定保存の恒久封鎖

- **Finding ID**: `CP3-S2-F03`
- **致命度**: **Major**
- **対応する不変条件**: `I-10`（`ABORTED` 対 `COMMITTED` 対 `INDETERMINATE` の永続化分類）、`I-13`（Failure Isolation：未完了保存・候補世代失敗による既存確定保存の非破壊・非封鎖）、`I-15`（Recovery Consistency）
- **対象ファイル・行**:
  - `backend/nsad_control/history.py:283-288, 486-496`（`History.create`, `inspect_histories`）
  - `backend/nsad_control/session.py:581-590, 1203`（`Session.begin_history`）
  - `backend/nsad_control/runner.py:92-110, 133`（`Runner.__init__`）
- **再現手順**:
  ```bash
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONPATH=backend \
    .venv/bin/python audit/control-p3-1-stage2/probe_a02_durability_and_ownership.py \
    --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a02 \
    --output /tmp/a02.json
  ```
  （ケース `a02_03_pre_head_abort_prior_checkpoint_isolation`：行 32 で手動チェックポイント `C1` を確定公開した後、① `unshare -Ur -m` 上の 32 MiB 実カーネル `tmpfs` で空きデータブロックを枯渇させて後方シーク `seek(10)` を実行し `0.jsonl` 書込で実カーネル `ENOSPC`（errno 28）を発生させる、および ② 実 `ext4` 上で `0.jsonl` 書込時の `EIO` を注入。その後、空き容量を完全回復して新規バックエンドプロセスを起動し、`GET /api/checkpoints` と `POST /api/checkpoints/{C1}/restore` を検証。）
- **期待値と実測値**:
  - **期待値**: 初回 `HEAD` が一度も書かれる前に中断した候補世代は未公開ステージング（例：`.staging-history-<uuid>` で作成し初回 `HEAD` 確定後に `history-<uuid>` へ原子改名、または `remove_stale_staging` 対象）として扱われ、再起動後に既存の確定済みチェックポイント `C1` が公開一覧に掲載されて **HTTP 200** で復元可能となる。
  - **実測値**: `History.create` が最初から本番名 `sessions/<id>/history-<uuid>` を作成するため、`0.jsonl` 書込失敗後に `HEAD` を持たない空ディレクトリが残存した。容量回復後の別プロセス再起動時に `Runner.__init__` → `inspect_histories` が `RevisionStateError("STORAGE_IO_ERROR", "ambiguous history without a committed frontier")` を送出して `self.checkpoints = []` とし、実カーネル `tmpfs`・実 `ext4` の双方で **`GET /api/checkpoints` が `[]` となり、`C1` の復元が HTTP 409 で恒久拒否された**。
- **修正の必要性**: **必須（Stage 3 移行条件）**
- **Stage 3 への影響**: 新規セッション開始・後方シーク・チェックポイント復元のすべてが `History.create` を呼ぶため、一時的なディスク満杯（`ENOSPC`）1 回で保存領域全体が再起動後も復旧不能となり、過去の確定済み保存物まで利用不能になる。

---

### `CP3-S2-F04` — 後続バッチの `ABORTED` 書込失敗による既確定接頭辞 pin 済み低速読出しの途中切断

- **Finding ID**: `CP3-S2-F04`
- **致命度**: **Minor**
- **対応する不変条件**: `I-20`（確定済み `(generation, head)` スナップショットに対する並行読出しの一貫性）
- **対象ファイル・行**:
  - `backend/nsad_control/history.py:364-368, 426`（`History.commit`, `History.iterate`）
- **再現手順**:
  ```bash
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONPATH=backend \
    .venv/bin/python audit/control-p3-1-stage2/probe_a06_concurrency_and_leaks.py \
    --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a06 \
    --output /tmp/a06.json
  ```
  （ケース `reader_slot_release_under_aborted_future_write_f04_diagnostic`：128 行（4 バッチ）確定後に `GET /api/export/records.jsonl` を 32 行読出し時点で確定バリア待機させ、後続バッチ `[128, 160)` の `HEAD` 更新前書込に `ENOSPC` を注入してから低速読出しを再開。）
- **期待値と実測値**:
  - **期待値**: 書込停止フラグ（`write_halted`）と既確定範囲の読出し破損フラグを分離すれば、後続バッチ `[128, 160)` が `HEAD` 更新前に `ABORTED` となっても、すでにディスク上で確定済みの `[0, 128)` を pin している進行中 `EXPORT` は完走できる。
  - **実測値**: `History.commit` の `except` が単一の `self.failed = True` を立て、`History.iterate` 行 426 が `if self.failed:` で即座に `RevisionStateError("STORAGE_IO_ERROR", "history read refused: history not readable")` を送出するため、ディスク上の `HEAD=128` が無傷であるにもかかわらず HTTP 200 送出開始済みのストリームが 32 行時点で途中切断された。なお `HistoryResponse.__call__` の `finally` により **`runner.readers` は確実に `0` へ解放され、枠リークやデータ破損は発生しない**。
- **修正の必要性**: **任意（推奨改善・Stage 3 移行ブロッカーではない）**
- **Stage 3 への影響**: fail-closed 側の挙動であり安全性違反や資源リークはないが、ディスク逼迫時の監査エクスポート回収性向上のためフラグ分離を推奨する。

---

## 4. 監査領域別の独立検証結果（`CP3-S2-A01`〜`CP3-S2-A06`）

### 4.1 `CP3-S2-A01`：正本・確定端・派生索引（`a01_canonical_and_index.json`）

| 試験ケース | 結果 | 検証内容 |
|---|---|---|
| `a01_01_sqlite_rebuild_and_frontier_cap` | **PASS** | 稼働中 SQLite 接続破棄時の fail-closed 拒否（後続 HTTP 409）、`History.recover` による正本 JSONL からの 96 行・制御ログ・`clock_ref` 完全一致再構築、および封印 `HEAD` を超える未参照末尾セグメント（`number + 1`）の非公開を確認 |
| `a01_02_partial_loss_wrong_hash_and_same_kind_swap` | **PASS** | SQLite `offsets` の部分欠損、不正セグメントハッシュ、同種別別行（行 5 ↔ 行 12）offset 置換の確実な拒否を確認 |
| `a01_03_semantic_cross_kind_offset_swap` | **FAIL (`CP3-S2-F01`)** | 異種別（`records` ↔ `control`）有効セグメント行置換が未検出となり、制御ログ露出および復元不能保存の公開を再現 |
| `a01_04_event_index_omission_and_spurious_detection` | **PASS** | 派生 `events` テーブルからのイベント削除（欠落）および偽 ordinal 挿入の双方を `History.events` が正本照合で検出・拒否することを確認 |
| `a01_05_clock_mapping_tamper_canonical_and_checkpoint` | **FAIL (`CP3-S2-F02`)** | 派生 `clocks` 改変が封印付き正本 JSONL イベント 10 件へ恒久混入し、復元不能保存も公開されることを再現 |
| `a01_06_segment_and_head_integrity_refusals` | **PASS** | セグメント 1 バイト反転、末尾 JSONL 切断、中間セグメント `1.jsonl` 欠損、`HEAD` 欠損（SQLite や残存セグメントからの推測合成ゼロ）、不正 HMAC、および正規鍵で再封印した `head` 件数不一致のすべてを拒否することを確認 |

### 4.2 `CP3-S2-A02`：耐久性・所有権・障害注入（`a02_durability_and_ownership.json`）

実 `ext4`（`/dev/vda`）および `unshare -Ur -m` 実カーネル容量制限 `tmpfs`（32 MiB）上で検証を実施した。`SIGKILL` はプロセス突然死の検証としてのみ扱い、物理電源断耐久性の証明としては扱わない。

| 試験ケース | 結果 | 検証内容 |
|---|---|---|
| `a02_01_commit_boundaries_and_syscall_faults` | **PASS** | 実 `ext4` 上で 7 境界（`segment`, `rename`, `committed`, `indexed`, `rechecked`, `before_publish`, `published`）× `{EIO, ENOSPC, SIGKILL}` = **21/21** ケース、ならびに短書込・4 段階 `fsync`（セグメントファイル、セグメント親ディレクトリ、`HEAD.next`、`HEAD` 親ディレクトリ → `PERSISTENCE_INDETERMINATE`）・SQLite 反映失敗のすべてで正本 `HEAD` 整合を確認 |
| `a02_02_real_kernel_tmpfs_enospc_mid_stream` | **PASS** | モック無しの実 Linux カーネル `ENOSPC`（errno 28）をコミット途中で発生させ、公開 `head=32`・正本回復 `HEAD=32` が無傷で維持されることを確認 |
| `a02_03_pre_head_abort_prior_checkpoint_isolation` | **FAIL (`CP3-S2-F03`)** | 初回 `0.jsonl` 書込での実カーネル `ENOSPC` および実 `ext4` `EIO` 後に再起動すると、`STORAGE_IO_ERROR` ラッチにより既存確定保存 `C1` の一覧・復元が HTTP 409 で封鎖されることを再現 |
| `a02_04_fork_isolation_and_contender_zero_tree_diff` | **PASS** | `os.fork()` 子プロセスの書込所有権非継承（書込拒否・ディスク無変更）および `STORAGE_LOCKED` 競合 `Runner` 起動前後の全ツリー（内容 SHA-256・ファイル集合・権限・`mtime_ns`・`inode`）完全ゼロ差分を確認 |
| `a02_05_path_replacement_post_stop_and_untrusted_revision_zero_writes` | **PASS** | ルート・セッション・世代ディレクトリ置換および子セグメント symlink 設置（`O_NOFOLLOW | O_EXCL` 拒否、リンク先無傷）、停止ラッチ後の追加書込ゼロ、発番記録不信 3 条件（`MISSING`, `CORRUPTED`, `ROLLED_BACK`）での全ツリー完全ゼロ変更を確認 |

### 4.3 `CP3-S2-A03`：世代・巻戻し・状態遷移（`a03_generations_and_transitions.json`）

| 試験ケース | 結果 | 検証内容 |
|---|---|---|
| `a03_01_p2_vs_stage2_multistep_equivalence` | **PASS** | P2 `main`（`cf7c224`）と Stage 2（`8f5822c`）で同一の多段操作列（前方シーク→後方 `auto` 基点シーク `450→230`（基点 `200` 再計算 30 行）→手動保存→通信途絶注入/解除→終端 `flush`→終端からの後方シーク `621→150`→手動復元→継続前進）を実行し、全レコード・制御履歴・集計 `tallies`・インシデント台帳・共通接頭辞・終端 `end` 単一性・旧 `rev` 6 操作の HTTP 409 拒否が完全一致 |
| `a03_02_pinned_old_generation_and_auto_clock_ref_tamper_fallback` | **PASS** | `gen0` スナップショット読出し途中に `seek(210)` + `comm_loss(True)` で `gen1` を分岐書き換えしても pin 中の読出しは `gen0` の `frame` 行のみを返し世代混在ゼロ。また `auto/00000200/adapter.json` が `clocks` 全量ではなく `clock_ref` を持つこと、および `clock_ref` ハッシュ改ざん再封印時に `auto_checkpoint_rejected` を記録して行 0 完全再計算へ安全フォールバックすることを確認 |
| `a03_03_durable_head_vs_published_frontier_and_orphan_non_adoption` | **PASS** | 前方シーク `0→96` の第 3 バッチで障害注入時、ディスク上の耐久 `HEAD` は `64` である一方クライアント公開端 `head` / `durable_head` は操作前の `0` に留まり、再起動後も孤立世代を自動採用しない（`session: None`, `healthy: True`）ことを確認 |
| `a03_04_stage3_operation_id_handoff_recorded` | **PASS** | `operation_id` 重複送信に対して P2 と同一契約（非退行）を確認し、Stage 3 `/api/v2` 自動再送導入前の必須引継ぎ事項 `CP3-S3-H01` として記録 |

### 4.4 `CP3-S2-A04`：固定 wheel との完全等価性（`a04_wheel_equivalence.json`）

`nsad_control` の観測・履歴・セッションコードを一切 import せず、固定 wheel 公開 API（`load_reference`, `CausalRateTransformer`, `NSADStreamingEngine`, `ContextConditionedNSADEngine`）を単行逐次実行する独立オラクルを構築し、ディスク上の HMAC 封印済み `HEAD` から SQLite 非経由で直接検証した正本分割 JSONL 全セグメント（連続実行 **1,229** セグメント、行 17,166 別プロセス冷間復元実行 **1,163** セグメント）と突合した。

- **浮動小数点比較許容誤差**: `0.0`（IEEE-754 完全一致・許容誤差拡大なし）
- **比較除外した揮発フィールドと理由**:
  - `returned_wall_utc`（実行壁時計時刻）、`latency_ms`（フレーム処理実測時間）、制御エントリの `wall_utc` / `checkpoint_id`（タイムスタンプ付き識別子）。これらは実行時刻に依存する運用メタデータであり、数学的観測出力・時計対応・イベント順序には一切影響しない。

| 検証項目 | 比較件数 | 不一致数 |
|---|---:|---:|
| 正本分割 JSONL レコード総数（入力 34,333 行 + 終端 `end` 1 件） | `34,334` | `0` |
| 独立逐次オラクル構造比較総数（座標/タグ/欠測、前処理レート、Core 全出力、Phase 2 全出力、イベント全件・返却順序、終端 `flush`、累積 `tallies`、インシデント集計、`operational_summary`、`identity_fingerprint`、HTTP `EXPORT` 2 系統） | `171,682` | `0` |
| 有効観測時計長（Core / Phase 2） | `34,296` / `34,089` | `0` |
| 四診断軸（`spatial_verdict`, `primary_channel_origin`, `ortho_dominant_sensor`, `primary_mechanism`）検証済みエピソード数 | `1,742` | `0` |
| 行 17,166 手動保存 → 別プロセス冷間復元後の全 34,334 正本レコード完全突合 | `34,334` | `0` |
| 既存 PR #2 固定投影オラクル（`scripts/replay_oracle.py`） | `314,603` | `0` |

### 4.5 `CP3-S2-A05`：有界メモリと性能（`a05_memory_and_perf.json`）

同一 CPU・実 `ext4`・1 スレッド BLAS 条件で、毎回新規 OS サブプロセスを交互起動（`P2_0 → S2_0 → P2_1 → S2_1 → P2_2 → S2_2`）して各 3 走測定した。直接サービス層処理と実 HTTP + WebSocket 付き `MAX` 再生を厳格に分離している。

#### (a) 直接サービス層処理（`replay-m_384-longest` 34,334 件、行 17,166 手動保存込み）全試行値

| 方式 | Trial | 終端 VmRSS (kB) | VmHWM (kB) | 傾き 10k→終端 (B/row) | 処理時間 (s) | 速度 (rows/s) | Core p50/p95/p99 (ms) | Phase 2 p50/p95/p99 (ms) | 行 17,166 保存 (s) | 別プロセス冷間復元 (s) | EXPORT RSS 増分 (kB) |
|---|---:|---:|---:|---:|---:|---:|---|---|---:|---:|---:|
| P2 `main` | 0 | `552,316` | `555,284` | `10,387.25` | `226.26` | `151.74` | `1.70 / 2.68 / 5.47` | `0.98 / 1.74 / 7.08` | `2.05` | `66.57` | `0` |
| P2 `main` | 1 | `554,240` | `557,276` | `10,392.50` | `220.41` | `155.77` | `1.68 / 2.49 / 5.23` | `0.97 / 1.63 / 6.84` | `1.94` | `65.84` | `0` |
| P2 `main` | 2 | `551,972` | `555,528` | `10,409.96` | `224.62` | `152.85` | `1.70 / 2.53 / 5.31` | `0.98 / 1.66 / 6.88` | `2.07` | `64.18` | `0` |
| **P2 中央値** | — | **`552,316`** | **`555,528`** | **`10,392.50`** | **`224.62`** | **`152.85`** | — | — | **`2.05`** | **`65.84`** | **`0`** |
| Stage 2 | 0 | `296,392` | `383,892` | `2,485.94` | `202.07` | `169.91` | `1.75 / 2.78 / 5.72` | `1.01 / 1.77 / 7.22` | `4.14` | `80.05` | `0` |
| Stage 2 | 1 | `296,136` | `383,892` | `2,472.59` | `199.44` | `172.16` | `1.70 / 2.71 / 5.64` | `0.98 / 1.72 / 6.95` | `4.00` | `82.66` | `0` |
| Stage 2 | 2 | `286,724` | `374,304` | `2,142.55` | `196.15` | `175.04` | `1.71 / 2.62 / 5.40` | `0.98 / 1.69 / 6.93` | `3.90` | `80.19` | `0` |
| **Stage 2 中央値** | — | **`296,136`** | **`383,892`** | **`2,472.59`** | **`199.44`** | **`172.16`** | — | — | **`4.00`** | **`80.19`** | **`0`** |

- 注記：直接処理ベンチマークでは行 `17,166` で旧形式の手動チェックポイント（`timeline.jsonl` `46.7 MB`、Stage 4 で有界化予定）を保存しているため、行 `16,000 → 18,000` で一時アロケーション（`VmRSS` `244,240 → 294,952 kB`, `VmHWM` `383,892 kB`）が生じる。保存完了後の行 `18,000 → 34,334`（16,334 行）での実効 RSS 増分はわずか `+1,440 kB`（約 `88 B/row`）である。
- Stage 2 固有指標（Trial 0〜2）：
  - `History.commit` 遅延（`2,167` 回）：`p50 = 22.68 ms`, `p95 = 28.17 ms`, `p99 = 31.31 ms`（Trial 0）
  - ランダム 1 行読出し（100 点）：`p50 = 0.55 ms`, `p95 = 0.72 ms`, `p99 = 0.90 ms`
  - ランダム 256 行ページ読出し（100 区間）：`p50 = 25.34 ms`, `p95 = 29.37 ms`, `p99 = 34.13 ms`
  - SQLite 消失からの冷間 `History.recover`（34,334 件 / 1,206 セグメント）：中央値 **`3.85 s`**（`3.76 / 3.85 / 3.87 s`）、再構築後 `VmHWM` **`221,964 kB`**
  - `auto` 保存（`00034200`）容量内訳：時計参照部 `adapter.json` は P2 `main` **`1,590,788 B`** → Stage 2 **`277 B`（`-99.98%`）**、固定エンジン host 部（`core.ckpt` + `phase2.ckpt` + `rates.pkl` + `manifest.json`）は `1,625,888 B`
  - コンテナ上限検査（全 3 走で確認）：`InputBlocks.cache_rows = 29 <= 256`、`History.cache_batches = 32 <= 32`、`History.bytes_cached = 2,196,947 <= 16,777,216`（16 MiB）、両 SQLite とも `PRAGMA cache_size = -4096`（4 MiB）、`PRAGMA temp_store = 1`（`FILE`）、`PRAGMA mmap_size = 0`、`auto_checkpoints` = `DiskMap`、`outages` = `Plan`。

#### (b) 実 HTTP + WebSocket 付き `MAX` 再生（手動保存なしの純粋通常運転、全 3 走）

| 方式 | Trial | サーバー終端 VmRSS (kB) | サーバー VmHWM (kB) | `MAX` 壁時計時間 (s) | `MAX` 速度 (rows/s) | 受信件数 | 完了後の新規 WS 全件再同期 (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| P2 `main` | 0 | `532,832` | `533,156` | `280.06` | `122.60` | `34,334` | `3.94` |
| P2 `main` | 1 | `533,440` | `534,056` | `264.09` | `130.01` | `34,334` | `3.81` |
| P2 `main` | 2 | `532,208` | `532,676` | `264.13` | `129.99` | `34,334` | `3.85` |
| **P2 中央値** | — | **`532,832`** | **`533,156`** | **`264.13`** | **`129.99`** | **`34,334`** | **`3.85`** |
| Stage 2 | 0 | `276,784` | `278,796` | `248.34` | `138.25` | `34,334` | `23.47` |
| Stage 2 | 1 | `275,704` | `277,560` | `249.99` | `137.34` | `34,334` | `23.55` |
| Stage 2 | 2 | `278,120` | `280,284` | `253.12` | `135.64` | `34,334` | `24.72` |
| **Stage 2 中央値** | — | **`276,784`** | **`278,796`** | **`249.99`** | **`137.34`** | **`34,334`** | **`23.55`** |

- 通常運転（WS 付き `MAX`）において、Stage 2 は **終端 RSS `-256,048 kB`（`-48.1%`）・VmHWM `-254,360 kB`（`-47.7%`）・スループット `+5.7%`** を達成した。
- 一方、34,334 行確定後に新規クライアントが旧 `/ws` へ接続して行 0 から全件再同期する場合は `3.85 s → 23.55 s` へ増加している。これは `app.py:328` の `current.records[cursor:cursor+240]` が `Log.__getitem__(slice)` を呼び、32 バッチキャッシュ外の過去セグメントを 1 行ごとに `History.read` で再読出しするためである（Stage 3 引継ぎ事項 `CP3-S3-H02` として記録）。

#### (c) 複数規模スケーリング（`U = 16 <= 64, L = 32 <= 64`）および `I-19` タグ包絡検証

| 規模 `N` | P2 `main` 行 1,000 RSS (kB) | P2 `main` 終端 RSS (kB) | P2 傾き (B/row) | Stage 2 行 1,000 RSS (kB) | Stage 2 終端 RSS (kB) | Stage 2 傾き (B/row) |
|---:|---:|---:|---:|---:|---:|---:|
| `2,000` | `230,360` | `236,596` | `6,382.47` | `229,256` | `229,852` | `610.00` |
| `6,000` | `232,644` | `263,888` | `6,482.50` | `230,492` | `231,832` | `208.31` |
| `18,000` | `247,944` | `350,888` | `6,329.00` | `235,592` | `238,344` | `131.31` |

| `I-19` タグ包絡ケース | 設定 (`U_MAX`, `L_MAX`) | 実測 (`U`, `L`) | `tag_envelope` | タグ完全保持（拒否/改名/集約ゼロ） | Phase 2 `state_memory_bytes()` | `unseen_tag_counts` キー数 | Phase 2 `HOLD` 行数 |
|---|---|---|---|---|---:|---:|---:|
| `within_u64_l64` | `(64, 64)` | `(64, 64)` | `"within"` | `True` (257 件) | `125,876` | `62` | `248` |
| `outside_u65` | `(64, 64)` | `(65, 16)` | `"outside"` | `True` (261 件) | `126,964` | `63` | `252` |
| `outside_l65` | `(64, 64)` | `(4, 65)` | `"outside"` | `True` (129 件) | `126,270` | `2` | `64` |
| `outside_novel_1500_tags` | `(64, 64)` | `(1502, 22)` | `"outside"` | `True` (1,503 件) | `125,876` | `1,500` | `1,500` |
| `unspecified_envelope` | `(0, 0)` | `(8, 12)` | `"unspecified"` | `True` (129 件) | `126,480` | `6` | `96` |

- `outside_novel_1500_tags` が示すとおり、未知タグが 62 種から 1,500 種へ増加しても `phase2.engine.state_memory_bytes()` は **`125,876 B` で完全に不変**である一方、エンジン内部の `operational_summary()["unseen_tag_counts"]` 辞書は `1,500` キーへ成長する。これにより、`state_memory_bytes()` がプロセス全体のメモリ指標ではないこと、ならびに入力を拒否・改名・集約せずにメモリ保証対象を `U <= U_max, L <= L_max` で区分する `I-19` の設計妥当性が実証された。

### 4.6 `CP3-S2-A06`：並行読出し・資源解放（`a06_concurrency_and_leaks.json`）

| 試験ケース | 結果 | 検証内容 |
|---|---|---|
| `asgi_4slot_limit_and_simultaneous_legacy_plus_export` | **PASS** | `/api/session/records`, `/api/session/control-log`, `/api/export/records.jsonl`, `/api/export/events.jsonl` の 4 枠同時確定バリア占有時に 5 件目全 HTTP ルートが **429**、5 件目 ASGI WebSocket が **1013** で拒否され、解放後に旧 API（チャンク逐次配信）と `EXPORT` が同時完走して `runner.readers == 0` に戻ることを確認 |
| `slow_pinned_reader_across_writes_and_generation_switch` | **PASS** | `G0`（192 行）の第 1 バッチ読出し後に確定バリアで停止させた状態で、`G0` への +128 行追記・SQLite `index.add` 更新、後方シーク `seek(40)` による `G1` 切替、`comm_loss(True)` による `lost` 行書換えを実行しても、低速読出しは `G0` の `frame` 192 行を完全一致で完走し、読出し終了後の `gc.collect()` で退役 `G0`（`weakref`）が解放されることを確認 |
| `keyset_iterator_sqlite_update_interleaving` | **PASS** | キーセット反復子 `snapshot()` の 1 行 `yield` ごとに `History.commit`（SQLite `index.add`）を挟み込んでも、カーソル保持なしで固定終端 `128` 行ちょうどで正常終了することを確認 |
| `real_tcp_4slot_disconnects_cancellations_and_fd_leaks` | **PASS** | 実 `uvicorn` TCP サーバー上で実 WebSocket 3 本 + `SO_RCVBUF=4096` 停止 TCP `EXPORT` 1 本の計 4 枠占有時、5 件目実 TCP HTTP が **429**、5 件目実 TCP WebSocket が **HTTP 403 握手拒否**（`app.py:284` が `accept()` 前に `close(1013)` を呼ぶため `uvicorn` が RFC 6455 Upgrade を 403 拒否し、`readers` は `4` を維持）となること、ならびに `EXPORT` 途中 TCP 切断 10 回・タスク `cancel()` 10 回・送信例外 10 回の計 **30 反復**後に `runner.readers == 0`、FD 差分 **`0`**（`30 → 30`）であることを確認 |
| `reader_slot_release_under_aborted_future_write_f04_diagnostic` | **PASS（Minor `CP3-S2-F04` 記録）** | 後続バッチの `ABORTED` 書込失敗時に `runner.readers` は `0` へ正常解放される一方、`History.failed` 結合により進行中低速読出しが途中中断される挙動（`CP3-S2-F04`）を確定バリアで再現 |

---

## 5. 再測定前データの保全と監査器自身の自己検証（Auditor Self-Verification）

### 5.1 保全された初回プローブ出力（削除なし）

監査規律（「失敗した試験や再測定前の値を削除しないこと」）に従い、`docs/qa/independent-control-p3-1-stage2/raw/` にプローブ側の集計修正前の生出力 2 件をそのまま保全している。

1. `pre_runner_fix_static_and_tests.json`：初回実行時、バックエンド `pytest` は終了コード `0` で全件成功していたが、`backend/pyproject.toml` の `addopts = "-q"` に CLI `-q` を重ねたため `-qq` となり件数行が出力されず `backend_pytest_passed: 0` と集計された点、およびフロントエンド試験が `vitest` ではなく `npm test`（`node --test`）であったため `npx vitest run` が終了コード `1` となった点を記録。JUnit XML 集計および `npm test` 呼び出しへ修正した確定実行が `static_and_tests.json`（`218 passed`, `7 passed`）である。
2. `pre_hold_string_fix_a05_memory_and_perf.json`：3 走ベンチマーク完了後の初回集計時、`probe_a05` が Phase 2 の未知タグ保留ラベル（正しくは `CONTEXT_UNSEEN_OR_THIN_HOLD`、`hold=True`）を Core 側のラベル名 `REFERENCE_INSUFFICIENT_HOLD` で検索していたため `phase2_hold_rows: 0` となっていた出力を保全。全ベンチマーク試行値を一切変更せず、`I-19` 包絡サブワーカーのみ正しいラベル名で再集計した結果が `a05_memory_and_perf.json` である。

### 5.2 監査集計器 `summarize.py` の失敗検出証明（`test_stage2_summarizer.py` 全 50 件合格）

PR #25 の監査基盤修正と同一の厳格ゲート原則を `audit/control-p3-1-stage2/{verdict_gate.py,summarize.py,test_stage2_summarizer.py}` に適用し、**50/50 テスト合格**を確認した。

- 実測生証拠に対する判定：`NO-GO`・終了コード **`1`**（失敗ゲート 3 件・Major 所見 3 件を自動導出、`approved_routes: []`）。
- 3 件の欠陥箇所のみを修復した健全対照証拠：`GO`・終了コード **`0`**（`approved_routes: ["Standard"]`、未検証の `Optimized` を無断承認しない）。
- 全 **29** 必須ゲート（28 生証拠ゲート + ライブ wheel 来歴ゲート）への単一失敗注入変異試験：29/29 すべてで **`NO-GO`・終了コード `1`** へ遷移。
- `all_passed` ヘッダと個別ケース結果が矛盾する生証拠：**`NO-GO`・終了コード `1`** で検出。
- 全 7 生証拠ファイルの個別欠損、JSON 破損・非オブジェクト JSON（`[]`, `"GO"`, `123`, `null`）、厳格型混同（`bool` 対 `int`：`1` 対 `True`、`False` 対 `0`）、および未実施経路要求（`--require-route Optimized`）：すべて **`INDETERMINATE`・終了コード `2`** で拒否。
- `audit/control-p3-1-stage2/README.md` 内の全再現コマンドを各スクリプトの `build_parser().parse_args()` でプログラム的に検証し、全 7 生証拠ファイルと `evidence.json` の生成導線が完全実行可能であることを確認。

---

## 6. 未実施事項・適用範囲外事項・Stage 3 必須引継ぎ事項

### 未実施事項（承認範囲から明示的に除外：`unexecuted_items`）

1. **実 `Optimized` 実行経路での独立検証**: 当監査ホスト（Intel Xeon @ 2.30GHz）は `Standard` へフォールバックするため非適格。`Standard` フォールバックは `Optimized` 合格として数えず、実 `Optimized` 適格機（AMD EPYC Zen 3 等）での検証を別途要する。
2. **実機物理電源断・仮想ブロックデバイス揮発書込消失クラッシュ試験**: コンテナ権限境界（`loop` / `dm-flakey` 非許可）のため未実施。`SIGKILL` は物理電源断耐久性の証明ではない。
3. **`ext4` / 容量制限 `tmpfs` 以外のファイルシステム（XFS, Btrfs, NFS 等）での検証**: 未実施。

### 今回の Stage 2 適用範囲外（後続 Stage 対象：`out_of_scope_items`）

1. **Stage 3 対象**: `/api/v2` ページング API、`/ws/v2` 有界テール同期、`operation_id` 冪等再送排除、React UI 側の有界リング化。
2. **Stage 4 対象**: 手動チェックポイント（`timeline.jsonl`）の有界・ストリーミング保存形式への移行。
3. **Stage 5 対象**: 100 万行定常耐久試験および P3.1 最終統合受入。

### Stage 3 への必須引継ぎ事項（Major 3 件解消後）

- **`CP3-S3-H01`（`operation_id` 付き制御操作の冪等再送排除と結果照会）**: Stage 2 では P2 と同じ `rev` 整合検査のみであり、`operation_id` 重複排除は未実装。Stage 3 でクライアント再送を導入する前に実装必須。
- **`CP3-S3-H02`（初期同期での `/ws/v2` 有界テール同期への移行およびスライス読出し最適化）**: 旧 `/ws` での長大履歴（34,334 行）冷間全件再同期は `Log.__getitem__(slice)` の 1 行単位読出しにより `23.55 s` を要するため、Stage 3 で `/ws/v2` 有界初期同期へ切り替えるとともに、範囲スナップショット（`list(records.snapshot(start, stop))`）を用いるバッチ読出しへ改善すること。
