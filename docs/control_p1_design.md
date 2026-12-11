# NSAD-Control — Control-P1 設計書（Persistence & Concurrency Hardening）

| 項目 | 内容 |
|---|---|
| 対象リポジトリ | `miosync-masa/NSAD-Control` |
| 凍結基準（MVP 承認済み実装） | `2f2470f9cd8113cdccaec636a54439d9c13c711f`（最終独立受入監査 PR #13：`GO`、マージコミット `3b93e7f4`） |
| NSAD 固定 wheel ピン | `lambda3_detector-0.1.1-py3-none-any.whl`（SHA-256: `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`、ソース `cc892877e63a3080b7bddf575c0b965f155cbbb3`） |
| 対象範囲 | CP1-A（永続化トランザクション）、CP1-B（保存領域のプロセス間排他制御）、CP1-C（復旧状態と不変条件 I-9〜I-15）、CP1-D（電源断模擬・I/O 障害注入・独立プロセス並行検証） |
| 非変更境界 | NSAD 本体・数学・閾値・固定 wheel・観測アダプター（[`observer.py`](../backend/nsad_control/observer.py)）・数値演算経路・MVP 監査証拠・UI 意匠 |

---

## 1. 設計目的と現状課題（Phase A 調査結果）

MVP（`2f2470f`）は単一バックエンド・通常の OS ファイル操作下で状態遷移不変条件 I-1〜I-8 を満たすが、電源断・ストレージ I/O 障害・複数プロセス並行起動に対して以下の構造的課題が残っていた。

1. **ディレクトリ `fsync` 失敗の黙殺**：[`checkpoints._fsync_dir`](../backend/nsad_control/checkpoints.py) および [`session._fsync_state_dir`](../backend/nsad_control/session.py) が `contextlib.suppress(OSError)` によりディレクトリ `fsync` の `EIO` / `ENOSPC` / `EROFS` を無視しており、ディレクトリエントリが永続化されていない状態でも保存成功・発番成功として公開され得た。
2. **新規作成された親ディレクトリの未永続化**：`mkdir(parents=True, exist_ok=True)` で新規作成された `storage`、`storage/state`、`storage/checkpoints`、`storage/sessions/<id>/auto` の親ディレクトリエントリに対して `fsync` が行われておらず、電源断時にサブディレクトリごと消失し得た。
3. **コミット結果不確定（`rename` 後の親ディレクトリ `fsync` 失敗）の未分離**：POSIX `rename` / `os.replace` は稼働中カーネル VFS 上の名前切替としては原子的だが、親ディレクトリの `fsync` が完了するまでは電源断後の耐久性が保証されない。`rename` 前に失敗した「未完了保存（`ABORTED`）」と、`rename` 後に親ディレクトリ `fsync` が失敗した「結果不確定保存（`INDETERMINATE`）」が区別されていなかった。
4. **状態更新と発番永続化の順序逆転・既存自動保存の先行削除**：
   - [`RevisionCounter.next`](../backend/nsad_control/session.py) が `_persist()` 完了前にメモリ上の `self.value` を更新していた。
   - [`Session.seek`](../backend/nsad_control/session.py)（後方シーク）が `self.host`・`self.records`・`self.next_row` を巻き戻した後に `_advance_rev()` を呼んでいたため、発番永続化失敗時に旧リビジョンのまま巻き戻し後の状態が残り得た。
   - [`Session._save_auto`](../backend/nsad_control/session.py) が新しいステージング完了前に既存の `auto/<row>` を `shutil.rmtree` で削除しており、保存失敗時に既存の確定自動保存を破壊し得た。
   - [`ensure_seal_key`](../backend/nsad_control/checkpoints.py) の破損鍵退避で、新しい一時鍵の書込・`fsync` 完了前に既存鍵を `os.replace` で移動していた。
   - [`Session.restore`](../backend/nsad_control/session.py) が受理検査完了前に `sessions/<id>` ディレクトリを作成し得た。
5. **プロセス間排他制御の不在と起動時 TOCTOU**：`asyncio.Lock` は単一プロセス内のみ有効であり、同一保存領域に対する 2 プロセス同時起動、シンボリックリンク／相対パス経由の二重起動、起動時検査からメンテナンス（一時ファイル掃除・鍵準備）までの TOCTOU を防止できなかった。

Control-P1 では、これらを個別の例外捕捉ではなく **永続化トランザクション層（[`persistence.py`](../backend/nsad_control/persistence.py)）** と **ディレクトリ inode リースによる単一書き込み所有権（`StorageLease`）** として統一設計する。

---

## 2. CP1-A：永続化トランザクション設計

### 2.1 基本原則（原子性と耐久性の分離）

1. **ファイル内容の耐久性（File Data Durability）**：
   - すべての制御側メタデータ書込（`revision.json`、`.revision-initialized`、`checkpoint-seal.key`、`timeline.jsonl`、`control.jsonl`、`manifest.json`）および [`ObservationHost.save`](../backend/nsad_control/observer.py) がステージング内に生成した全メンバーファイル（`core.ckpt`、`phase2.ckpt`、`rates.pkl`、`adapter.json`）について、書込バイト数の完全一致検査（短い書き込み `short write` の即時検出）および `os.fsync(file_fd)` を必須とする。
2. **ディレクトリエントリの耐久性（Directory Entry Durability）**：
   - `os.rename` / `os.replace` / `os.link` は VFS 名前空間上の原子的切替のみを保証し、電源断後の永続性は保証しない。名前変更・リンク公開の直後に必ず親ディレクトリ FD（`O_RDONLY | O_DIRECTORY | O_CLOEXEC`）へ `os.fsync(dir_fd)` を実行する。**`OSError` の抑制（`suppress`）は一切行わない。**
3. **祖先ディレクトリの再帰的耐久性保証（Ancestor Directory Durability — CP1-M01 対応）**：
   - `ensure_durable_dir(target, *, boundary)` は `mkdir` 実行時に親ディレクトリを未同期集合へ記録し、`fsync` 成功時にのみ解除する。さらに、前回試行の中断や前プロセスの `SIGKILL` により `target` がすでに VFS 上に存在する場合であっても早期 return せず、**毎回 `boundary`（保存領域ルート、および未同期親がある場合はその親）から `target` までの全ディレクトリ階層をトップダウンで `os.fsync` する**。これにより、初回作成時の親 `fsync` 失敗後に再試行された場合でも、親エントリの耐久性が確認される前に HTTP 200 が返ることを防止する。

### 2.2 トランザクション結果の 3 値分類

すべての永続化トランザクション（手動保存・台本保存・内部自動保存・発番記録・封印鍵）は以下の 3 状態に厳密分類する。

| 分類 | 例外型 / 戻り値 | 発生境界 | VFS と不揮発ディスクの関係 | システム動作 |
|---|---|---|---|---|
| **確定（`COMMITTED`）** | 正常終了 | 祖先ディレクトリ `fsync`、`rename` / `replace` / `link` **および** 親ディレクトリ `fsync` がすべて成功 | 一致（電源断後も確定状態が保持される） | メモリ状態更新・`checkpoint_saved` 記録・公開一覧への反映を許可 |
| **未完了（`ABORTED`）** | `PersistenceAbortedError`（`OSError` 派生） | 祖先 `fsync`・ステージング書込・短い書込・ファイル `fsync`・ステージングディレクトリ `fsync`・`rename` 自体の失敗（**公開名前変更の成立前**） | 一致（最終名は未作成または旧確定値のまま無傷） | 一時ファイル／ステージングを除去。既存の確定保存・旧リビジョン・稼働セッションを一切破壊しない（Failure Isolation）。手動保存は HTTP 503、付随保存（`scripted` / `auto`）は `checkpoint_save_failed` / `auto_checkpoint_failed` を記録してストリーム整合を維持（D-22 / I-8.4） |
| **結果不確定（`INDETERMINATE`）** | `PersistenceIndeterminateError`（`RevisionStateError` 派生；付随保存の `except OSError` による誤捕捉・継続を防ぐため意図的に `OSError` 非派生） | `rename` / `replace` / `link` が VFS 上で成功した**後**、親ディレクトリ `fsync`（または旧バックアップ退避後の確定 `fsync`）が失敗 | **乖離の可能性あり**（稼働中 VFS には新エントリが見えるが、電源断後に残るか消失するか不確定） | **確定成功として通知しない**。公開スナップショットの切替前に障害を検知し、全プロセスの公開一覧（`GET /api/checkpoints`・`status.checkpoints`）から当該保存を隔離し、`checkpoint_saved` を記録せず、ランナーを即座に **`PERSISTENCE_INDETERMINATE` フェイルクローズ停止状態**へラッチして以後の全変更操作を HTTP 409 で拒否する |

> **電源断後・プロセス再起動後・非所有競合読取時の収束性（CP1-M03 / CP1-R01 / CP1-R02 対応）**：ステージング内の全ファイル `fsync`・ステージングディレクトリ `fsync`・先行する `revision.json`（$\ge r$）および `checkpoint-seal.key` の確定は、すべて `os.rename(staging, final)` **より前**に完了している。
> - 実際に電源断が起きた場合、再起動後のディスク状態は「`final` が存在しない」か「全メンバー・HMAC 封印・発番下限が揃った正規保存として存在する」の二択に収束する。
> - **保存領域の実体と親エントリ（CP1-R01・R03）**：設定パスと実体パスが、所有リースのディレクトリ FD と同一の `(st_dev, st_ino)` を指すことを確認する。所有者は実体パスを保存・復元・同期の基準に使い、各変更操作で設定パスも再照合する。リンク置換や実体の移動で一致を失えば `OWNERSHIP_LOST`。新所有者は別名から起動しても実体の親を同期する。親同期失敗が継続する場合は起動時に `STORAGE_IO_ERROR` で停止する。
> - **公開台帳と読取用スナップショット（CP1-R02）**：所有者は `fsync(checkpoints/)` の成功後、`state/published-checkpoints.json` を原子的に置換し、`fsync(state/)` を完了する。次に全量書込みとファイル同期を済ませた `state/checkpoint-list.json` を原子的に公開する。所有者および競合側の一覧と復元受理はこのスナップショットだけを参照する。台帳の置換から親同期までの間に競合側が起動しても、前回の公開スナップショットが見える。公開後のスナップショットのディレクトリエントリは復旧可能であり、保存の耐久性は確定済み台帳と保存本体で保証する。
> - **新所有者の起動時再確定（CP1-M03）**：健全な新所有者はリクエスト受付前に、実体の親、保存領域と各管理ディレクトリ、各チェックポイントのファイルを同期する。完全性を満たした保存集合で台帳を確定し、その後で公開スナップショットを再構築する。旧版の保存領域やスナップショットが消失した場合も同じ手順を使う。再確定に失敗した所有者の一覧は空とし、変更操作を HTTP 409 で拒否する。

### 2.3 永続化対象別の厳密手順

1. **封印鍵（`state/checkpoint-seal.key`）**：
   - `ensure_durable_dir(storage / "state", boundary=storage)`（`storage.parent`・`storage`・`state` を順に `fsync`）
   - `state/.checkpoint-seal.key.<uuid>.tmp` を `0600`（`O_WRONLY | O_CREAT | O_EXCL`）で作成し、32 バイト全量書込検証 → `os.fsync(fd)` → `os.close(fd)`。**一時鍵が完全に永続化されるまで既存の破損鍵には一切触れない。**
   - 既存鍵が無い場合：`os.link(tmp, key_path)` → `os.unlink(tmp)` → `fsync_dir_strict(state_dir)`。
   - 既存鍵が破損（非通常ファイルまたは 32 バイト以外）の場合：既存鍵が通常ファイルなら `os.link(key_path, damaged_path)` で退避リンクを作成したうえで `os.replace(tmp, key_path)` により最終名を単一原子操作で新 32 バイト鍵へ置換（通常ファイル以外の場合は退避移動直後に `os.replace`）し、`fsync_dir_strict(state_dir)` を実行する。最終名が空や欠損になる瞬間を作らない。
2. **発番記録（`state/revision.json` ＋ `state/.revision-initialized`）**：
   - `ensure_durable_dir(state_dir, boundary=storage)`
   - 初回は `.revision-initialized` に `initializing-control-p1.1` の行を原子的に設置し、`state/` を同期する。これは発番の外部公開前であることを示す。準備用の `.bootstrap-revision-*.tmp` は旧版の発番一時ファイルと区別する。
   - `state/.revision-<pid>-<uuid>.tmp` に `{"last_rev": candidate}` を全量書込検証 → `os.fsync(fd)` → `os.close(fd)` → `os.replace(tmp, revision.json)` → `fsync_dir_strict(state_dir)`。
   - 初回はその後、同じ標識を `initialized` の行へ原子的に置換し、再び `state/` を同期する。必要な同期がすべて成功してからメモリ上の `self.value`、稼働セッション、初回応答を更新する。記録を置換する前に通常のエラーで中断した場合は新設した準備標識の削除を試みる。クラッシュ像に準備標識が残った場合も、矛盾する履歴がなければ排他所有者が再開できる。
   - `revision.json`・完了標識・保存本体の形式は従来と同じ。`INITIALIZING` の再開には、準備標識を解釈できる Control-P1.1 以降を使用する。完了前に旧実装へ切り替えて同じ領域に発番させる運用は対象外とする。
   - `Session.seek`（後方シーク）では、`self.host`・`self.records`・`self.next_row` を変更する**前**に新しいリビジョンの永続化を完了させる。
3. **公開チェックポイント（`manual` / `scripted`）**：
   - 封印鍵の確定 → `ensure_durable_dir(storage / "checkpoints", boundary=storage)`（`storage.parent`・`storage`・`checkpoints` を毎回 `fsync`）→ `.staging-<uuid>` 作成 → `ObservationHost.save` 4 ファイル＋`timeline.jsonl`＋`control.jsonl`＋HMAC 封印済み `manifest.json` 書込 → ステージング内全通常ファイルのサイズ検証と `fsync_file_strict` → `fsync_dir_strict(staging)` → `os.rename(staging, final)` → `fsync_dir_strict(checkpoints_dir)` → `record_published_checkpoint`（台帳の一時書込・ファイル同期・原子的置換・`state/` の同期）→ ファイル同期を済ませた `state/checkpoint-list.json` の原子的置換 → `checkpoint_saved` ログ追記。
   - 稼働中の追加は耐久台帳の ID 集合に対して行う。公開ビューの欠損、破損、旧状態は台帳の入力にしない。稼働中に台帳を失った場合は既存の公開情報から推定せず、保存を中断する。復元前に必要なビュー再構築も健全な所有者が台帳から行う。再構築のみの I/O エラーは 503 とし、台帳と稼働セッションを保持する。
   - 健全な新所有者は起動時に既存の台帳を保持し、確定名に残った保存を再同期する。台帳未収載の保存を追加するには、マニフェスト、全必須メンバーのサイズと SHA-256、既存鍵での HMAC 封印を検証し、ファイルと親の同期を完了する。これにより旧版や台帳未作成時の中断も扱う。破損台帳は採用せず安全停止する。非所有プロセスは同期済み台帳から設置されたビューのみを参照する。
4. **内部自動チェックポイントと退避版の非破壊復旧（`sessions/<session_id>/auto/<row:08d>/`：`auto` — CP1-M02 対応）**：
   - `Session.__init__` では空の `sessions/<id>` を先行作成しない（拒否された復元がディスクを変更しないことを保証）。
   - `_save_auto` 実行時に `ensure_durable_dir(auto_root, boundary=storage)` → `.staging-<uuid>` に 4 ファイル＋封印済み `manifest.json` を書込 → 全ファイル `fsync_file_strict` → `fsync_dir_strict(staging)`。
   - 既存の `final` が存在する場合でも**ステージング完了前に削除しない**。コミット直前に `final` を `.{name}.prev-<uuid>` へ退避改名し、`os.rename(staging, final)` が失敗した場合は直ちに `.prev-<uuid>` を `final` へ戻して `fsync_dir_strict(auto_root)` を実行する。成功時は**先に `fsync_dir_strict(auto_root)` で新しい `final` の永続化を確定させた後**に `.prev-<uuid>` を除去し、再度 `fsync_dir_strict(auto_root)` を実行する。
   - **退避直後の `SIGKILL` に対する復旧規則（`reconcile_checkpoint_root` / `remove_stale_staging`）**：`.staging-*` は未確定として除去する一方、`.{name}.prev-*` は決して無条件削除しない。正規名 `name` が不在またはメンバーハッシュ不完全であり、かつ `.{name}.prev-*` がマニフェスト＋全メンバー SHA-256 完全性を満たす場合、`.{name}.prev-*` を正規名 `name` へ原子的に復元改名して `fsync` する。正規名 `name` が完全性を満たし、かつ `name` と親ディレクトリの `fsync` が完了した場合にのみ、旧退避版 `.{name}.prev-*` を除去する。

---

## 3. CP1-B：保存領域のプロセス間排他制御と信頼境界

### 3.1 ディレクトリ inode `flock` によるゼロファイル排他リース（`StorageLease`）

MVP の停止状態要件（**「発番記録不信の停止状態では、起動前後の保存領域全体の差分がファイル名・inode・サイズ・モード・ディレクトリ `mtime_ns` を含め完全ゼロであること」**）と、CP1-B の要件（**「排他取得後に健全性を検査する」「ロックファイル削除・再作成による排他分裂を防止する」「シンボリックリンク・別名パスによる二重起動を防止する」**）を同時に満たすため、保存領域内に `.lock` ファイルを作成するのではなく、**保存領域ルートディレクトリ自身のオープン FD に対するカーネル `flock`** を採用する。

1. **正規化とオープン**：
   - `storage` がシンボリックリンクであっても、壊れたリンクや通常ファイルであれば即座に非所有停止とし、既存ディレクトリであれば `os.open(storage, O_RDONLY | O_DIRECTORY | O_CLOEXEC)` でディレクトリ inode を直接開く（ディレクトリ内のファイル作成ゼロ、`mtime_ns` 不変）。
   - `storage` がまだ存在しない完全新規パス（`not exists and not is_symlink`）の場合のみ、親ディレクトリを `ensure_durable_dir` で確保したうえで `os.mkdir(storage, 0o700)` を試行（競合時の `FileExistsError` を許容）し、開いた FD の `os.fstat(fd)` とパス上の `os.stat(storage)` の `(st_dev, st_ino)` 一致を確認する。
2. **非ブロッキング排他ロック取得**：
   - `fcntl.flock(fd, LOCK_EX | LOCK_NB)` を実行する。
   - Linux カーネルの `flock` はオープンファイル記述子を介して基礎となるディレクトリ inode に結合されるため、相対パス（`./a/../var`）、末尾スラッシュ、シンボリックリンク（`/tmp/alias -> /tmp/var`）のいずれから開いても**同一のカーネル inode ロックで競合**し、2 番目のプロセスは即座に `BlockingIOError`（`EWOULDBLOCK`）を受け取る。
   - 保存領域内にロックファイルを持たないため、`rm storage/.lock` によるロックファイル削除・再作成型の排他分裂（split-brain）が原理的に発生しない。
3. **ディレクトリ置換検知（Identity Pinning）**：
   - リース取得時点の `(st_dev, st_ino)` を記録し、起動メンテナンスおよび各書き込みトランザクションの直前に `verify_still_valid()` で `os.fstat(lock_fd)` と `os.stat(storage)` の `(st_dev, st_ino)` 一致およびパス種別（ディレクトリ維持）を検証する。外部主体が `mv var var.bak && mkdir var` でルートディレクトリ自体を差し替えた場合、即座に `OWNERSHIP_LOST` を検知してフェイルクローズ停止する。
4. **起動シーケンス（TOCTOU の解消と起動時耐久性再確定）**：
   - `Runner(storage)` は **① `StorageLease` の排他取得 → ② リース保持下での `RevisionCounter(storage)` 読み取り検査 → ③ `revisions.healthy == True` の場合のみ、一時ファイル掃除・`reconcile_storage_durability(storage)`（`storage`/`state`/`checkpoints`/`sessions/*/auto` の `.prev-*` 復元・`.staging-*` 除去・全階層 `fsync` 再確定）・封印鍵準備 → ④ 再確定完了後にのみ `list_checkpoints(storage)` を公開** の順で実行する。
   - シークや再生などの長い操作では、取得済みリースをワーカーへ渡し、内側の保存・発番が同じリースを検証する。設定・実体パスの消失や置換で `OWNERSHIP_LOST` になったら、失効した操作からルートを再作成することなく HTTP 409 で停止する。単独の CLI で新規ルートを開く場合は従来どおり新規リースを取得する。
   - エンジンのシリアライズには既存のステージングディレクトリの FD を渡す。保存中の改名に重なった場合、エンジン内部の親ディレクトリ作成が元のパスを作り直さず、次の所有権検査で公開を止める。旧領域に残った未公開ステージングは、健全な所有者が起動時に整理する。
   - 排他取得に失敗したプロセス（`STORAGE_LOCKED`）は、保存領域に一切触れず（差分ゼロ）、読み取り専用のフェイルクローズ停止状態で起動し、理由を公開して全 9 種の変更 POST 操作を HTTP 409 で拒否する。
   - `revisions.healthy == False`（`MISSING` / `CORRUPTED` / `ROLLED_BACK`）と判定された停止プロセスは、検査完了時点で恒久的な読み取り専用停止状態にラッチされたうえでディレクトリ FD のリースを解放する。一方、③ の起動時耐久性再確定 `fsync` が失敗した場合は `STORAGE_IO_ERROR` としてフェイルクローズ停止し、未同期のチェックポイント一覧を公開しない（`checkpoints = []`）。
5. **同一プロセス内リエントラント性と独立プロセス保護の両立**：
   - プロセス内のアクティブリース表（`(st_dev, st_ino)` キー＋`threading.RLock`）により、稼働中 `Runner` プロセス内部のワーカースレッドや同一プロセス内テストヘルパーからの永続化呼び出しは保持中のリースを再利用・直列化する。
   - `Runner` を介さない独立プロセスの低水準書き込み（別プロセスからの `RevisionCounter.next()`、`ensure_seal_key()`、`Session.save_checkpoint()` 等）も内部でスコープ付き `StorageLease` を要求するため、稼働中バックエンドが存在する保存領域への別プロセス直接書き込みも `StorageOwnershipError` で確実に拒否される。
6. **異常終了・正常終了・`os.execv` 再起動時の引き継ぎ**：
   - **`SIGKILL`・クラッシュ**：OS カーネルがプロセス終了時に全 FD を自動クローズするため、残留ロックファイル掃除なしで即座に次プロセスへ引き継がれる。
   - **正常終了**：`Runner.stop()`（FastAPI `lifespan` 終了時）および `Runner.close()` がワーカースレッド停止後に `flock(LOCK_UN)` と `os.close(fd)` を実行する。
   - **`POST /api/system/restart`（`os.execv`）**：`replace_process()` が `os.execv` 直前に `runner.release_for_exec()` でポンプ・エグゼキュータを静止させてリース FD を明示解放する（さらに `O_CLOEXEC` により `execv` 境界での FD 漏洩も二重に防止する）。万一、`execv` の瞬間に外部の競合プロセスが先にロックを奪取した場合でも、置換後の新プロセスは起動時の `flock(LOCK_EX | LOCK_NB)` で `STORAGE_LOCKED` を検知し、二重書き込みを起こさず安全停止する。

### 3.2 信頼境界（Trust Boundary）

| 主体 | 想定挙動 | Control-P1 の保証 |
|---|---|---|
| **協調的な複数バックエンド／CLI プロセス** | `NSAD-Control` の `Runner`・`Session`・`RevisionCounter`・`checkpoints` を通じて保存領域へアクセスする独立プロセス（別ポート起動・自動再起動重複・シンボリックリンク経由起動を含む） | カーネル inode `flock` により書き込み所有者を**常に最大 1 プロセス**に厳密制限。非所有プロセスによる保存領域変更は **0 バイト** |
| **ロックを無視する同一 UID の外部非協調プロセス** | シェルからの `rm` / `mv` / 直接ファイル改ざん等、`flock`（POSIX 勧告ロック）を呼ばずに直接ファイルシステムを書き換える同一権限プロセス | POSIX 勧告ロックで事前阻止することは**不可能であり主張しない**。代わりに ① ルートディレクトリ置換の `(st_dev, st_ino)` 検知（`OWNERSHIP_LOST`）、② 各発番・開始・復元前の `RevisionCounter` 再検査（欠損・破損・巻き戻りの `Fail Closed` 検知）、③ チェックポイント復元時の HMAC-SHA256 封印・メンバー SHA-256・再演算ビット照合により、**事後の不整合受理・静かなリビジョン巻き戻しを拒否（Fail Closed）**する |
| **別 OS ユーザー／ネットワーク外部主体** | ローカルホスト上の他ユーザーまたはリモート接続 | 保存領域ディレクトリ `0700`・封印鍵 `0600`（専用サービスアカウント所有を運用要件とする）および `LocalOnlyMiddleware`（ループバック限定）により遮断 |

---

## 4. 障害モデル・対応環境・保証範囲

### 4.1 想定する障害モデル

1. **プロセス障害**：任意の命令境界での `SIGKILL`、未捕捉例外、ワーカー中断、プロセス強制再起動。
2. **OS / ファイルシステム I/O 障害**：`EIO`（物理／仮想 I/O エラー）、`ENOSPC`（容量枯渇）、`EROFS` / `EACCES`、短い書き込み（要求バイト数未満の `write`）、ファイル `fsync` 失敗、ディレクトリ `fsync` 失敗（`rename` 前および `rename` 後）、`rename` / `replace` 失敗。
3. **電源断・揮発キャッシュ消失（Power-Loss / Volatile Write Loss）**：`os.fsync` が完了していないファイルデータ、および親ディレクトリへの `os.fsync` が完了していないディレクトリ作成・`rename`・`replace`・`link`・`unlink` が不揮発ストレージへ到達せず消失（または未同期操作間で部分適用）するクラッシュ。

### 4.2 対応 OS・ファイルシステムと未検証領域の明示

| 層 | 保証の前提条件・検証状況 | 保証範囲外・実機配備時の追加要件 |
|---|---|---|
| **OS / カーネル** | Linux（カーネル `flock(2)` のディレクトリ FD 対応、`fsync(2)` のファイル／ディレクトリ対応、POSIX 原子的 `rename(2)`）。Ubuntu 24.04 / Linux 6.18（`ext4`・`overlayfs`・容量制限 `tmpfs`）で実測検証 | Windows（ディレクトリ `fsync`・POSIX 原子的置換の契約が異なる）、NFSv2/v3 や `flock` をローカルエミュレートするネットワーク共有 FS（共有ネットワーク配備は対象外） |
| **ファイルシステム** | ローカル POSIX ジャーナリング／CoW FS（**推奨：`ext4`（`data=ordered` または `data=journal`、`barrier=1`）、`xfs`、`btrfs`**） | ディレクトリ FD への `fsync` が `EINVAL` 等を返す特殊仮想 FS（Control-P1 は耐久性を偽装せずエラーとして Fail Closed する） |
| **ストレージデバイス** | OS の `fsync(2)` がデバイスの不揮発メディア（または電源保護付きキャッシュ）までフラッシュされる設定（Write Barrier 有効・嘘のキャッシュ完了を返さないドライブ設定） | **`SIGKILL` 試験はプロセス急死時の検証であり、物理電源断耐久性の証明ではない。** 本開発 VM ではカーネル容量制限 `tmpfs`（実 `ENOSPC`）、実 `ext4` マウント、および未 `fsync` ファイル／ディレクトリ操作を揮発消失・部分順序適用する電源断クラッシュシミュレータ（Alice/CrashMonkey 型モデル）まで検証済み。物理 SSD/NVMe の PLP（Power-Loss Protection）やドライブキャッシュのハードウェア実電源遮断試験は実機配備環境での対象となる |
| **数値演算経路** | 本開発環境（Intel Xeon）では `Standard` 経路で全検証を実施 | 実 `Optimized` 経路の独立確認は適格ハードウェアを有する Codex 独立 QA 環境へ引き継ぐ |

---

## 5. CP1-C：状態遷移モデルと追加不変条件（概要）

既存の [`docs/state_transition_model.md`](state_transition_model.md) の I-1〜I-8 を無変更で維持し、第 5 節として以下の不変条件 **I-9〜I-15** を形式化する（詳細は同文書第 5 節を参照）。

- **I-9（Single Writer — 単一書き込み所有権）**：同一保存領域（正規化された同一 `(st_dev, st_ino)`）に対して書き込み所有リースを保持するプロセスは常に最大 1 つであり、リース非保持プロセスは保存領域を一切変更しない。
- **I-10（Durable Publication — 永続化確定後の公開）**：メンバーファイル・マニフェスト・親ディレクトリ（新規作成祖先を含む）すべての `fsync` 成功が確認される前に、チェックポイント保存成功や新規発番を外部へ確定公開しない。`rename` 後の親ディレクトリ `fsync` 失敗（`INDETERMINATE`）は確定成功として扱わない。
- **I-11（Revision Uniqueness — 発番の一意性）**：クラッシュ・電源断（未同期書き込み消失を含む）・再起動・並行起動をまたいでも、一度外部へ公開またはチェックポイントに記録されたリビジョン番号は二度と再使用されない。
- **I-12（Checkpoint Integrity — チェックポイント完全性）**：一覧公開および復元受理されるチェックポイントはすべて完全なメンバー・有効な HMAC 封印・モデル同一性・制御ログ不変条件・ストリーム再演算ビット一致を満たす。
- **I-13（Failure Isolation — 障害隔離）**：`ABORTED` または `INDETERMINATE` となった永続化障害は、既存の確定済みチェックポイント（`manual`・`scripted`・既存の確定 `auto`）、確定済み封印鍵、確定済み発番記録を破壊しない。
- **I-14（Fail Closed — 不信・不確定時の安全停止）**：保存領域の所有権取得失敗（`STORAGE_LOCKED`）・所有権喪失（`OWNERSHIP_LOST`）・発番記録不信（`MISSING` / `CORRUPTED` / `ROLLED_BACK`）・コミット結果不確定（`PERSISTENCE_INDETERMINATE`）のいずれかが発生した場合、直ちに全変更操作を HTTP 409 で拒否し安全停止する。起動時停止（`STORAGE_LOCKED` および発番記録不信）では保存領域全体の差分ゼロを維持する。
- **I-15（Recovery Consistency — 復旧後の全体整合）**：任意の障害点・クラッシュ・所有権引き継ぎから復旧した新プロセスにおいて、稼働状態・タイムライン・制御ログ・公開スナップショット・WebSocket 再同期（旧リビジョンクライアントの全件再送と旧操作 409 拒否）が一貫して成立する。

---

## 6. CP1-D：障害注入・並行検証計画と受入基準

### 6.1 永続化・電源断障害注入マトリクス（[`scripts/cp1_fault_injection_harness.py`](../scripts/cp1_fault_injection_harness.py)）

| 注入境界 | 注入障害種別 | 検証する双方向性質 |
|---|---|---|
| ① ファイル書込途中 | 短い書込（short write）、`EIO`、`ENOSPC`（模擬＋実カーネル `tmpfs` 容量上限）、サブプロセス `SIGKILL` | `ABORTED` 分類・ステージング残骸非公開・既存確定保存の完全保全（復元 200）・再試行後の正常保存 |
| ② ファイル `fsync` 前後 | `fsync` `EIO`/`ENOSPC`、`SIGKILL`、未 `fsync` データ揮発クラッシュ | 未 `fsync` ファイルが最終名に現れないこと、既存保存無傷 |
| ③ ディレクトリ `fsync`（新規親／ステージング）前後 | ディレクトリ `fsync` `EIO`、新規親未 `fsync` 電源断消失 | **`suppress(OSError)` 廃止の確認**：ディレクトリ `fsync` 失敗で必ず保存・発番が拒否されること；新規作成親ディレクトリが `ensure_durable_dir` で `fsync` され電源断モデルで消失しないこと |
| ④ `rename` / `replace` 前後 | `rename` `EIO`/`ENOSPC`（前＝`ABORTED`）、`rename` 直後の親ディレクトリ `fsync` `EIO`（後＝`INDETERMINATE`） | `rename` 前失敗は `ABORTED` で継続可能；**`rename` 後の親ディレクトリ `fsync` 失敗は `INDETERMINATE` として HTTP 200 を返さず、公開一覧に出さず、`PERSISTENCE_INDETERMINATE`（以後の操作 409）へ遷移すること** |
| ⑤ 発番記録（`revision.json`）確定前後 | 書込前／`replace` 前 `EIO`/`ENOSPC`、`replace` 後の `state/` `fsync` `EIO`、後方 `seek` 中の発番失敗、電源断揮発クラッシュ | `replace` 前失敗ではメモリ上の `rev` もセッション位置も変化しないこと；`replace` 後 `fsync` 失敗では `PERSISTENCE_INDETERMINATE` 停止；クラッシュ後も発行済み `rev` が再使用されないこと |
| ⑥ 封印鍵（`checkpoint-seal.key`）生成・破損鍵置換前後 | 一時鍵書込中の `ENOSPC`/`SIGKILL`、公開 `fsync` 失敗、電源断揮発クラッシュ | 0 バイト／部分鍵が最終名に現れないこと；破損鍵置換中の一時鍵書込失敗で元の破損鍵が消失しないこと |
| ⑦ 保存成功通知の直前・直後 | 確定直前／確定直後のサブプロセス `SIGKILL` および揮発キャッシュ破棄クラッシュ | 通知前に未確定なら非公開または完全有効な収束状態のみ；通知後（確定 `COMMITTED` 後）なら揮発キャッシュを全破棄しても別プロセスから HTTP 200 で完全復元できること |

### 6.2 独立プロセス並行検証マトリクス（[`scripts/cp1_concurrency_harness.py`](../scripts/cp1_concurrency_harness.py)）

すべて独立した OS プロセス（`subprocess` / 別 Python インタプリタ）で実行する。

1. **同一保存領域への 2 プロセス同時起動**（新規領域および既存保存あり領域）：勝者 1 プロセスのみ `HEALTHY`/`FRESH` 稼働し、敗者プロセスは `STORAGE_LOCKED`（全 POST 409）かつ保存領域への変更ゼロ。
2. **起動メンテナンス中の競合**：破損鍵退避・残留 `.staging-*` 掃除を含む起動処理中に第 2 プロセスが同時起動しても競合破壊が起きないこと。
3. **発番処理中の競合**：稼働バックエンドの発番中に別プロセスから `Runner` または `RevisionCounter.next()` を試行しても `StorageOwnershipError` で拒否され、発番連番の重複・欠損・上書きがゼロであること。
4. **保存・復元中の競合**：手動／台本保存および復元中に別プロセスが保存・復元・起動を試行しても拒否され、進行中のトランザクションと保存物が無傷であること。
5. **ロック所有者の `SIGKILL` と引き継ぎ**：保存・再生中の所有者プロセスを `SIGKILL` した直後に新プロセスが所有権を引き継ぎ、残留 `.staging-*` を安全に掃除して確定済み保存から完全復元（WebSocket 全件再同期・旧 `rev` 409 拒否）できること。
6. **所有権引き継ぎ時（`POST /api/system/restart` `os.execv` を含む）の競合**：再起動引き継ぎ中に待機プロセスと競合させても、常に最大 1 プロセスのみが所有者となり、敗者は安全停止すること。
7. **別名パス・シンボリックリンク経由の二重起動**：`/path/to/var` に対しシンボリックリンク `/path/to/link_var` や相対パス `./sub/../var/` から第 2 プロセスを起動しても同一 inode として排他拒否されること。
8. **MVP 停止状態の差分ゼロ維持**：`revision.json` 欠損＋破損封印鍵＋残留一時ファイルの保存領域で起動・409 確認・終了した前後、および `STORAGE_LOCKED` 敗者プロセスの起動・409 確認・終了の前後で、保存領域のツリー全体（パス・内容・サイズ・モード・inode・ディレクトリ `mtime_ns`）の差分がゼロであること。

### 6.3 MVP 非回帰基準

- 数値オラクル：7 シナリオ・各 92,445 比較・不一致 0
- 状態機械走査：130 遷移・失敗 0
- 実 Chromium UI 検証：全 7 シナリオ＋停止画面検証
- 既存バックエンド全試験・フロントエンド全 7 試験合格
- 固定 wheel SHA-256（`df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`）および [`observer.py`](../backend/nsad_control/observer.py) 不変
