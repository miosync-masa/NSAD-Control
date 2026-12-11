# NSAD-Control 状態遷移モデルと不変条件

本書は `NSAD-Control` バックエンド（[`session.py`](../backend/nsad_control/session.py)・[`runner.py`](../backend/nsad_control/runner.py)・[`checkpoints.py`](../backend/nsad_control/checkpoints.py)）の保存復元・タイムライン・操作履歴に関する状態空間、状態遷移、および不変条件を定義する。

NSAD 本体（wheel ピン・数学・閾値・数値経路）は不変の決定論的オラクルとして扱い、Control 層が所有するストリーム進行・リビジョン・疎な操作履歴・3 種のチェックポイント生成と復元の整合性を規定する。

---

## 1. 状態空間

シナリオ $S$ の有限入力行数を $N = \mathrm{rows} > 0$ とする。システムの状態は保存領域状態 $\Sigma_{\mathrm{storage}}$ と稼働セッション状態 $\Sigma_{\mathrm{session}}$ の組で表される。

### 1.1 保存領域状態 $\Sigma_{\mathrm{storage}}$

| 構成要素 | 保存先 | ドメイン・役割 |
|---|---|---|
| 封印鍵 $K$ | `state/checkpoint-seal.key` | 32 バイト（`0600`）。一時ファイルへの書込・`fsync`・ハードリンクで原子的に公開。復元経路では新規生成しない |
| リビジョン発番器 $R_{\mathrm{storage}}$ | `state/revision.json`（＋初回発番標識 `state/.revision-initialized`） | 単調増加整数（未使用の新規保存領域のみ初期値 $-1$・初回発番 $0$）。`fsync`＋原子的置換で永続化。使用済みの保存領域では発番記録を信頼できる場合に限り復旧し、欠損・破損・検出可能な巻き戻りがある場合は時刻や `mtime` から番号を合成せず、既存保存物を無変更のまま保全して全変更操作を HTTP 409 で拒否する |
| 公開チェックポイント集合 $\mathcal{C}_{\mathrm{session}}$ | `checkpoints/<id>/` | `kind` $\in \{\text{"manual"}, \text{"scripted"}\}$、`SESSION_FILES` 6 ファイル＋封印済み `manifest.json`（`nsad_control_checkpoint_v3`）。ステージング `.staging-*` は一覧・復元対象外 |

### 1.2 稼働セッション状態 $\Sigma_{\mathrm{session}}$

| 変数 | 型・ドメイン | 意味 |
|---|---|---|
| `session_id` | `str` | セッション識別子（復元時はチェックポイントの `session_id` を継承） |
| `epoch_id` | `int` ($\ge 0$) | ストリームエポック識別子 |
| `next_row` ($h$) | `int` $\in \{0, \dots, N, N+1\}$ | 観測ヘッド位置。未終了時は次に処理する入力行番号（$0 \le h \le N$）、有限終端到達後は $N+1$ |
| `finished` | `bool` | 有限ストリーム終端（`flush()` 実行・`kind == "end"` 行確定）に到達したか |
| `rev` ($r$) | `int` ($\ge 0$) | 現在のタイムラインリビジョン |
| `known_revs` | `set[int]` | 現 `Session` インスタンス自身が発行したリビジョン集合（WebSocket 差分同期の信頼境界） |
| `rewinds` | `list[tuple[int, int]]` | `(rev, base_row)` の履歴（旧リビジョンのクライアントが保持可能な接頭辞上限の算出用） |
| `records` | `list[dict]` | 観測タイムライン行の列（長さ $h$） |
| `control_log` ($L$) | `list[dict]` | 疎な操作・運用イベント履歴 $[e_0, e_1, \dots, e_{m-1}]$（追記専用） |
| `outages` | `list[[a, b, source]]` | 通信途絶区間計画（`source` $\in \{\text{"scenario"}, \text{"operator"}\}$） |
| `host` | `ObservationHost` | `CausalRateTransformer`、Core `NSADStreamingEngine`、Phase 2 `ContextConditionedNSADEngine`、および両エンジンの `ValidClock` |
| `auto_checkpoints` / `_auto_fingerprints` | `dict[int, ...]` | 現プロセスが `AUTO_CHECKPOINT_ROWS`（200 行）ごとに保存したシーク基点（`HOST_FILES`）とメモリ上のビット完全状態指紋 |

---

## 2. 状態遷移図と操作規則

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Active : start_session (rev := next, h := 0, finished := false)
    Idle --> Active : restore(ckpt) (rev := next > ckpt.rev, h := ckpt.next_row, finished := false)

    state Active {
        [*] --> Observing
        Observing --> Observing : advance / play / forward seek (0 <= h <= N, rev unchanged)\n[may trigger scripted save & auto save mid-operation]
        Observing --> Observing : backward seek (h := base -> target < origin, rev := next)\n[may trigger scripted save & auto save BEFORE seek is logged]
        Observing --> Observing : pause / set_speed / set_comm_loss / manual save\n(h unchanged, rev unchanged)
        Observing --> Finalised : advance at h == N -> flush() (h := N + 1, finished := true)
        Finalised --> Finalised : pause / set_speed / set_comm_loss(false)\n(logs at row = N + 1; manual save & set_comm_loss(true) refused 400)
        Finalised --> Observing : seek(target <= N) (h := base -> target, finished := false, rev := next)\n[may trigger scripted save & auto save mid-seek]
    }

    Active --> Active : start_session / restore(ckpt) (new Session instance, rev := next)
```

### 各遷移における `next_row`・`rev`・`control_log`・保存発生点の関係

| 操作 | `next_row` ($h$) の変化 | `rev` ($r$) の変化 | `control_log` への記録時点 | 操作中に発生し得る保存 |
|---|---|---|---|---|
| `start_session` | $0$ | 新規発番 $r_0$ | 初期化時に `session_started`（`row=0, rev=r_0`） | なし |
| `advance` / `play`（`_pump`） | $h \to h' \le N$（終端で $N+1$） | 不変 | `play` 開始時・`pause` 時、または `ledger_continuity` / 保存成否記録時 | 各行完了後に台本保存（`scripted`）・内部自動保存（`auto`） |
| 前方 `seek(target > h)`（未終了時） | $h \to \mathrm{target} \le N$ | 不変 | **再演算完了後**に `seek`（`row=target, rev=r`） | 再演算途中の各行で `scripted`・`auto` |
| 後方 `seek(target < h)` または `finished` からの `seek` | 基点 $b \le \mathrm{target}$ へ巻戻し後 $b \to \mathrm{target} \le N$ | **単調増加** $r \to r' > r$（再演算開始前） | **再演算完了後**に `seek`（`row=target, rev=r'`）。基点拒否時は巻戻し前に旧 $r$ で `auto_checkpoint_rejected` | 再演算途中の各行（**$r'$ の操作ログがまだ 0 件の状態を含む**）で `scripted`・`auto` |
| `manual save`（`POST /api/checkpoints`） | 不変（$0 \le h \le N$、`finished` 時は 400） | 不変 | **マニフェスト・`control.jsonl` 書込完了後**に `checkpoint_saved` | 当該 `manual` 保存 |
| `restore(ckpt)` | $h_{\mathrm{ckpt}} \in [0, N]$ | **単調増加** $r \to r' > \max(R_{\mathrm{storage}}, r_{\mathrm{ckpt}})$ | 受理完了時に保存済み `control.jsonl` へ `restored`（`row=h_ckpt, rev=r'`）を追記 | なし |
| `set_comm_loss(active)` | 不変 | 不変 | 開閉変化時に `comm_loss_simulation`（`finished` 時の新規 `active=True` は 400 拒否） | なし |

---

## 3. システム不変条件

### I-1（観測位置とタイムラインの一対一対応）
任意の公開状態で $|\mathrm{records}| = h = \mathrm{next\_row}$ が成り立ち、すべての $0 \le k < h$ について $\mathrm{records}[k].\mathrm{row} = \mathrm{records}[k].\mathrm{seq} = k$ である。観測位置 $h$ は前進・後退の双方を取り得る。

### I-2（有限ストリーム終端ドメインと途絶区間境界）
- $\neg\mathrm{finished}$ のとき $0 \le h \le N$ であり、すべてのタイムライン行は `kind` $\in \{\text{"frame"}, \text{"lost"}\}$ を持つ。チェックポイント保存（`manual` / `scripted` / `auto`）および新規の通信途絶模擬開始（`set_comm_loss(True)`）は $\neg\mathrm{finished}$ のときに限り許可される。したがって全チェックポイントの保存位置は $0 \le h_{\mathrm{ckpt}} \le N$、全途絶区間 $[a, b, \mathrm{src}]$ は $0 \le a \le N$ かつ $b \in \{\mathrm{None}\} \cup \{a+1, \dots, N+1\}$ を満たす。
- $\mathrm{finished}$ のとき $h = N + 1$ であり、末尾行 $\mathrm{records}[N]$ のみが `kind == "end"`（`flush()` 結果）を持つ。

### I-3（リビジョンの単調増加と発番記録の信頼に基づくフェイルクローズ復旧）
リビジョン $r$ は新規セッション開始、チェックポイント復元、および後方シーク（`finished` からのシークを含む）のたびに厳密に増加し、同一保存領域内で再発行されない。保存領域の復旧は**発番記録 `state/revision.json` を信頼できる場合にのみ**許可する。
- **初回発番**：履歴の痕跡がない `FRESH` または準備標識で未発行と確認した `INITIALIZING` に限り、準備標識、発番記録、完了標識を同期してからリビジョンを払い出す。詳細は I-17 を参照。
- **健全な発番記録での復旧**：`state/revision.json` が `{"last_rev": n}`（`int` かつ $n \ge 0$）として読み取れ、かつ保存領域内の全マニフェスト・制御ログ（`checkpoints/*` および `sessions/*/auto/*`）および現プロセスの既発行値以上の $n$ を保持している場合に限り、次の発番を $n + 1$ 以上から継続する。このとき、未保存リビジョンを含む旧リビジョンのクライアントは再起動・別プロセス復元後の WebSocket 再接続で必ず全件再同期（`keep_until = 0, control_keep_until = 0`）され、旧リビジョン指定の操作は HTTP 409 で拒否される。
- **不信時の読み取り専用起動とフェイルクローズ停止（時刻合成の禁止・保存領域全体の差分ゼロ）**：起動処理はまず保存領域を読み取り専用で検査し、発番記録が信頼できる（未使用 `FRESH` または健全 `HEALTHY`）と判定した後にのみ、ディレクトリ作成・未完一時ファイル／ステージング掃除・封印鍵の準備および破損鍵退避（`ensure_seal_key`）を行う。使用済みの保存領域において `state/revision.json` の**欠損**（`MISSING`）・**破損／型不正**（`CORRUPTED`）・**検出可能な巻き戻り**（`ROLLED_BACK`：$n$ が保存物または既発行の到達リビジョン未満）のいずれかが検出された場合、壁時計やファイルシステム `mtime` から新しいリビジョン番号を合成してはならない。停止状態では診断表示のみを行い、保存領域内でのファイル・ディレクトリの作成・削除・移動を一切行わず（破損した封印鍵や未完一時ファイルが同時に存在する場合を含め、起動前後の保存領域全体の差分はゼロ）、`GET /api/session`・`GET /api/system`・WebSocket `status` の `revision_state`（`healthy: false, status, reason`）および UI アラートで復旧不能理由を表示したうえで、全変更操作（`start`・`restore`・`play`・`pause`・`speed`・`seek`・`comm-loss`・`checkpoints` 保存・`restart`）を HTTP 409（`RevisionStateError`）で拒否する。

### I-4（操作ログの過去リビジョン保持と起点整合）
`control_log` $L = [e_0, \dots, e_{m-1}]$ は空でなく（$m \ge 1$）、$0$ から欠番なく連番付けされ（$e_i.\mathrm{index} = i$）、先頭 $e_0$ は必ず当該シナリオの `session_started`（`row == 0`）である。後方シークや復元は過去リビジョンの操作記録を削除しない。

### I-5（操作ログの辞書式単調性）
すべての項目について $0 \le e_i.\mathrm{rev} \le r$（現在または保存時点のリビジョン以下）であり、隣接項目 $(e_i, e_{i+1})$ について辞書式順序が成り立つ：

$$e_i.\mathrm{rev} < e_{i+1}.\mathrm{rev} \quad \lor \quad \bigl(e_i.\mathrm{rev} = e_{i+1}.\mathrm{rev} \;\land\; e_i.\mathrm{row} \le e_{i+1}.\mathrm{row}\bigr)$$

### I-6（操作ログの疎性とリビジョン別位置制約）
`control_log` は操作・ライフサイクル事象のみを記録する**疎なイベント列**である。そのため、リビジョン $r$ が開始されてから最初の制御ログ項目が書かれる前（例：後方シークの再演算途中で発生する `scripted` 保存、あるいは保存トランザクション内で `checkpoint_saved` 追記前に書き出される `control.jsonl`）において、**現在リビジョン $r$ のログ項目が 0 件である正規チェックポイントが成立する**。

位置制約はリビジョンごとに分離される：
- **現在リビジョンの項目**（$e_i.\mathrm{rev} = r$）：現在のヘッド／保存位置以下でなければならない（$0 \le e_i.\mathrm{row} \le h_{\mathrm{ckpt}} \le N$）。
- **過去リビジョンの項目**（$e_i.\mathrm{rev} < r$）：現在の保存位置 $h_{\mathrm{ckpt}}$ による制約を受けず、ストリーム全体の有効ヘッド範囲 $0 \le e_i.\mathrm{row} \le N + 1$（過去リビジョンが `finished` に達した後の `pause` / `speed` 等の $N+1$ を含む）のみを満たせばよい。

### I-7（決定論的再演算等価性）
任意の $\neg\mathrm{finished}$ 状態において、両エンジン・前処理器・有効観測時計の正規化状態指紋 `state_fingerprint(host)` と観測タイムライン `records`（壁時計・処理遅延の揮発 2 項目を除く）は、同一入力ストリームおよび `[0, h)` に制限した途絶計画を行 $0$ から 1 行ずつ再演算した結果 `replay(h)` とビット単位で完全一致する。

### I-8（全チェックポイント種別の即時公開・正規復元可能性・不整合拒否）
1. **即時公開**：操作完了後の手動保存だけでなく、`seek` や `play` 処理中に生成されたすべての `scripted` チェックポイントは、当該操作の完了（または例外中断）時点で即座に公開一覧（`GET /api/checkpoints` および `GET /api/session` の `checkpoints`）へ反映される。
2. **正規保存の無誤拒否**：正規に生成・公開された `manual` / `scripted` チェックポイントは同一環境・同一保存領域（同一プロセスおよび `SIGKILL`・異なる `PYTHONHASHSEED` の別プロセス）で `Session.restore` により常に受理（HTTP 200）され、`auto` チェックポイントは後方シーク時の `Session._auto_base` により正規基点として受理される。
3. **不整合保存の無誤受理と副作用ゼロ**：中断された保存（`.staging-*`）、未封印・別鍵封印・改ざんマニフェスト、別位置・別シナリオ・別種別（`auto` ↔ `manual`/`scripted`）メンバーの混在、および I-4〜I-6 に違反する制御ログは、保存領域の鍵で再封印された場合であっても多層受理検査（構造 → メンバー SHA → HMAC 封印 → NSAD 由来 → ペイロード SHA → モデル同一性 → 位置整合 → 履歴集計 → 制御ログ不変条件 → 同一ストリーム再演算照合）により HTTP 400（`CheckpointRejected`）で拒否され、稼働中セッションの状態を一切変更しない。
4. **保存失敗時の整合維持**：前進処理に付随する `scripted` / `auto` 保存が I/O 障害等で失敗しても、観測行と公開ヘッドの一致は維持され、失敗は `control_log` に記録される。

---

## 4. 状態遷移ベースの検証との対応

上記の不変条件 I-1〜I-8 は [`backend/tests/test_state_machine_properties.py`](../backend/tests/test_state_machine_properties.py) の参照状態機械 `ReferenceControlStateMachine` および全シナリオ走査スクリプト [`scripts/qa2_state_machine_scan.py`](../scripts/qa2_state_machine_scan.py) により、以下の全組み合わせで自動検証される。

- 前進・後退・連続後方シーク・行 0／終端境界シーク（`finished` 到達後の操作と巻戻しを含む）
- 非同期再生（`play`）・一時停止（`pause`）・速度変更（`speed`）・再開
- 手動保存（`manual`）・シーク／再生途中の台本保存（`scripted`、複数保存点を含む）・200 行ごとの内部自動保存（`auto`）
- シナリオ途絶・運用者途絶模擬と復旧（行 0、行 1、タグ切替境界、HOLD 区間を含む）
- 未知指令タグによる Phase 2 `HOLD` と凍結累積台帳のビット完全保持
- 反復復元および `SIGKILL`・異なる `PYTHONHASHSEED` による別プロセス復元
- ステージング中断および `manual` / `scripted` / `auto` 保存失敗注入からの回復
- 再封印を含む 15 種の制御ログ・種別・メンバー改ざんに対する双方向拒否検証

---

## 5. 永続化トランザクション・書き込み所有権・障害復旧モデル（Control-P1）

本節は既存の I-1〜I-8 をすべて維持したうえで、電源断・OS クラッシュ・ストレージ I/O 障害・複数プロセス並行起動に対する保存領域所有権と永続化トランザクションの状態空間および追加不変条件 **I-9〜I-15** を定義する（設計詳細は [`docs/control_p1_design.md`](control_p1_design.md) を参照）。

### 5.1 所有権状態 $\Omega_{\mathrm{lease}}$ と永続化トランザクション状態 $\Theta_{\mathrm{tx}}$

保存領域ルートディレクトリ（正規化された `(st_dev, st_ino)`）に対する各プロセスの所有権状態 $\Omega_{\mathrm{lease}}$ と、個別書き込みトランザクション状態 $\Theta_{\mathrm{tx}}$ は以下の遷移に従う。

```mermaid
stateDiagram-v2
    [*] --> AcquiringLease : Runner(storage) / standalone writer
    AcquiringLease --> StopLocked : flock(LOCK_EX | LOCK_NB) -> EWOULDBLOCK\n(STORAGE_LOCKED, zero disk diff, all POST -> 409)
    AcquiringLease --> InspectingRevision : flock acquired on storage dir FD

    InspectingRevision --> StopUntrusted : MISSING / CORRUPTED / ROLLED_BACK\n(latch read-only stop, release flock, zero disk diff, all POST -> 409)
    InspectingRevision --> ActiveOwner : FRESH or HEALTHY\n(startup cleanup & durable seal key under held flock)

    state ActiveOwner {
        [*] --> Ready
        Ready --> Staging : begin tx (verify (st_dev, st_ino), ensure_durable_dir)
        Staging --> Ready : pre-rename I/O fault -> ABORTED\n(cleanup staging, prior saves & rev untouched)
        Staging --> RenamedVFS : files fsynced + staging dir fsynced -> atomic rename/replace
        RenamedVFS --> Ready : parent dir fsync OK -> COMMITTED\n(revision / seal / auto)
        RenamedVFS --> CatalogDurable : public save parent and catalog fsync OK
        CatalogDurable --> Ready : atomic checkpoint-list replacement -> publish
    }

    ActiveOwner --> StopIndeterminate : post-rename durability or publication error -> INDETERMINATE\n(PERSISTENCE_INDETERMINATE, unconfirmed save hidden, all POST -> 409)
    ActiveOwner --> StopOwnershipLost : storage dir (st_dev, st_ino) replaced externally\n(OWNERSHIP_LOST, all POST -> 409)
    ActiveOwner --> Released : stop() / close() / execv handoff / SIGKILL (kernel FD close)
```

| 停止／稼働状態 | `revision_state.healthy` | `storage_state.owned` | 変更 POST 応答 | 保存領域への書き込み |
|---|---|---|---|---|
| `FRESH` / `INITIALIZING` / `HEALTHY`（`ActiveOwner`） | `true` | `true` | 通常処理。初回発番は完了同期後に公開 | 排他リース保持下で許可 |
| `MISSING` / `CORRUPTED` / `ROLLED_BACK`（`StopUntrusted`） | `false` | `false`（検査後解放） | 全 9 操作 **HTTP 409** | **一切禁止（起動前後差分ゼロ）** |
| `STORAGE_LOCKED`（`StopLocked`） | `false` | `false` | 全 9 操作 **HTTP 409** | **一切禁止（起動前後差分ゼロ）** |
| `OWNERSHIP_LOST`（`StopOwnershipLost`） | `false` | `false` | 全 9 操作 **HTTP 409** | **検知以降一切禁止** |
| `PERSISTENCE_INDETERMINATE`（`StopIndeterminate`） | `false` | `true`（停止ラッチ） | 全 9 操作 **HTTP 409** | **検知以降一切禁止** |

### 5.2 追加不変条件（I-9〜I-15）

#### I-9（Single Writer — 単一書き込み所有権）
任意の時点において、同一保存領域（シンボリックリンク・相対パス・末尾スラッシュ等を解決した同一カーネルディレクトリ inode `(st_dev, st_ino)`）に対し書き込み所有リース（ディレクトリ FD 上の `flock(LOCK_EX)`）を保持するプロセスは**最大 1 つ**である。
- 起動時健全性検査・起動メンテナンス（一時ファイル／ステージング掃除・封印鍵準備）・発番・保存・復元はすべて当該排他リースの保持下で実行する。操作をワーカーへ委譲する場合も同じリースを渡し、シーク・再生中の自動保存や台本保存まで引き継ぐ。元のルートが消失・置換された場合はそのリースを失効させ、ルートの作成や再取得を行わない。
- 設定パスと同期対象の実体パスは、所有リースのディレクトリ FD と同一の inode を指す。別名で起動した場合も、実体の親を同期し、各変更前に設定パスと実体の両方を照合する。
- 排他取得に失敗したプロセス（`STORAGE_LOCKED`）は保存領域内のいかなるファイル・ディレクトリも作成・変更・削除しない。

#### I-10（Durable Publication — 永続化確定後の公開）
いかなる永続化対象（手動保存・台本保存・自動保存・発番記録・封印鍵）も、① `storage.parent`（保存領域ルートの親エントリ）および `boundary`（保存領域ルート）から対象ディレクトリまでの全祖先ディレクトリの `fsync`（前回中断や前プロセス急死でディレクトリが既に VFS に存在する場合の再試行・引き継ぎを含む）、② 全メンバーファイルの全量書込検証とファイル `fsync`、③ ステージングディレクトリの `fsync`、④ 原子的な `rename` / `replace` / `link`、⑤ 公開先親ディレクトリの `fsync`、および（公開チェックポイントの場合は）⑥ 確定公開台帳 `state/published-checkpoints.json` の原子的更新と `state/` ディレクトリ `fsync` の**すべてが成功した後**でなければ、いかなるプロセス（所有者および `STORAGE_LOCKED` 等の非所有読取プロセスを含む）からも確定状態として外部へ公開してはならない。
- ④ の成立前に失敗したトランザクションは **未完了（`ABORTED`）** とし、ステージングを除去して確定公開しない。`storage.parent` を含む祖先ディレクトリの `fsync` が失敗した後の同一プロセス再試行または別プロセス引き継ぎでも、当該祖先の `fsync` が確認されるまで発番・保存成功（HTTP 200）を返さない。
- ④ の成立後に ⑤（親ディレクトリ `fsync`）または ⑥（確定公開台帳更新）が失敗したトランザクションは **結果不確定（`INDETERMINATE`）** として明示的に区別し、HTTP 200（保存成功）や `checkpoint_saved` ログを返さず、所有者・非所有プロセスのいずれの公開チェックポイント一覧（`GET /api/checkpoints`・`status.checkpoints`）にも掲載しない。台帳と `state/` の同期後、所有者が `state/checkpoint-list.json` を原子的に切り替える。全プロセスの一覧と復元受理は、同期済み台帳に基づくこの公開スナップショットを参照する。スナップショット切替前に停止した場合は前回の公開状態が維持される。

#### I-11（Revision Uniqueness — クラッシュ・並行起動をまたぐ発番の一意性）
発行されたリビジョン番号 $r$ は、プロセス急死（`SIGKILL`）・未 `fsync` 書き込みの揮発消失を伴う電源断クラッシュ・再起動・複数プロセス並行起動をまたいでも再使用されない。
- 新しいリビジョン $r$ は `state/revision.json` の `os.replace` と `state/` ディレクトリの `fsync` が完了するまでメモリ上の `RevisionCounter.value` にも稼働 `Session` にも反映されない。
- 後方 `seek` では、`Session` の観測ヘッド・タイムライン・エンジン状態を巻き戻す**前**に新リビジョン $r'$ の永続化確定を完了させる。
- これにより、ディスク上に永続化され得るすべてのチェックポイント $c$ について常に $c.\mathrm{rev} \le R_{\mathrm{storage}}$ が成立し、健全復旧時は常に $r_{\mathrm{next}} > R_{\mathrm{storage}}$ が払い出される。

#### I-12（Checkpoint Integrity — クラッシュ収束を含むチェックポイント完全性）
公開一覧に掲載され、または `Session.restore` / `Session._auto_base` により受理されるすべてのチェックポイントは、対応する入力位置 $h_{\mathrm{ckpt}}$ の正規状態と完全に一致する（I-7・I-8）。
- 全メンバーファイルおよび HMAC 封印済み `manifest.json` の `fsync` とステージングディレクトリ `fsync` を `os.rename(staging, final)` より前に完了させることで、任意の時点で電源断が発生しても、再起動後のディスク状態は「`final` が存在しない」か「全メンバー・HMAC 封印・発番整合を完全に備えた正規チェックポイントとして存在する」のいずれかに収束し、部分書き込み・未封印・混在状態のチェックポイントが受理されることはない。

#### I-13（Failure Isolation — 永続化障害の隔離）
永続化途中での任意の障害（`SIGKILL`、`EIO`、`ENOSPC`、短い書き込み、`fsync` 失敗、`rename` 失敗、電源断による揮発書き込み消失）は、すでに確定済みのチェックポイント（`manual`・`scripted`・既存の確定 `auto`）、確定済みの `state/revision.json`、および既存の `state/checkpoint-seal.key`（破損鍵置換中の一時鍵書込失敗時における元の鍵ファイルを含む）を一切破壊しない。
- `Session._save_auto` は新ステージングの全ファイル・ディレクトリ `fsync` が完了するまで既存の `auto/<row>` を移動せず、退避版 `.{row}.prev-*` は新 `final` の完全性と親ディレクトリ `fsync` が確定した後にのみ削除する。退避直後・新ステージング公開前の `SIGKILL` 後も、復旧整理（`reconcile_checkpoint_root` / `remove_stale_staging`）は唯一の確定版である `.{row}.prev-*` を削除せず正規名 `auto/<row>` へ復元する。
- `Session.restore` は全多層受理検査に合格するまで保存領域内にディレクトリやファイルを作成しない。

#### I-14（Fail Closed — 不信・不確定・非所有時の安全停止）
以下のいずれかの条件が検出された場合、バックエンドは推測や時刻合成による継続を行わず、直ちにフェイルクローズ停止状態へ遷移して全変更 POST 操作を HTTP 409 で拒否する：
1. 保存領域の排他リース取得失敗（`STORAGE_LOCKED`）
2. 稼働中の保存領域ルートディレクトリ inode 置換・消失（`OWNERSHIP_LOST`）。処理中も永続化境界で再検査し、失効時は進行中の操作を409で停止する。書込途中のステージングは復旧時に整理する。
3. 使用済み保存領域における発番記録の欠損・破損・巻き戻り（`MISSING` / `CORRUPTED` / `ROLLED_BACK`、I-3）
4. `rename` / `replace` / `link` 成立後の親ディレクトリ `fsync` 失敗による永続化結果不確定（`PERSISTENCE_INDETERMINATE`）
5. 起動時の保存領域耐久性再確定 `fsync`（`storage.parent` の親同期を含む）の失敗（`STORAGE_IO_ERROR`；未同期の保存一覧も非公開とする）

特に起動時停止（1 および 3）では、保存領域全体に対するファイル・ディレクトリの作成・変更・削除・移動は一切行われない（保存領域差分ゼロ）。

#### I-15（Recovery Consistency — 復旧後の全体整合）
任意の障害注入点・`SIGKILL`・電源断クラッシュ・所有権引き継ぎ（`os.execv` 再起動を含む）の後に新たに排他所有権を取得して健全起動したプロセスにおいて：
1. 公開一覧構築およびリクエスト受付より前に、未完了ステージング（`.staging-*`）および一時ファイルの除去、中断された自動保存退避版（`.prev-*`）の正規名への非破壊復元、ならびに `storage.parent`（および同一マウント上位祖先）・`storage`・`state/`・`checkpoints/`・`sessions/*/auto/` 全階層の `fsync` 再確定と `state/published-checkpoints.json` の確定後、`state/checkpoint-list.json` を再構築する。旧版の保存領域やスナップショットの消失も同じ手順で復旧する。
2. 確定済みチェックポイントからの復元後、`host` 内部状態・`records` タイムライン・`control_log`・公開スナップショット（`GET /api/session` / WebSocket `status`）は I-1〜I-8 をすべて満たして一致する。
3. 旧プロセスまたは旧リビジョンを参照する WebSocket クライアントは `keep_until = 0, control_keep_until = 0` で全件再同期され、旧リビジョン指定の変更操作はすべて HTTP 409 で拒否される。

### 5.3 Control-P1.1 の補足不変条件（D-35）

**I-16 公開ビューの一方向派生。** 保存本体 → 耐久台帳 → 公開ビューの順にコミットする。稼働中の台帳の追加元は健全な台帳だけとする。公開ビューは台帳の同期後に限り所有者が再構築できる。初回の空集合を除き、台帳の欠損・破損が疑われる稼働中の更新を拒否する。コールド起動時に台帳へ新たに採用する本体は、確定名、全メンバーの完全性、既存鍵による封印、親階層までの再同期を必要とする。公開ビューを再同期前の台帳へ直接フォールバックさせない（I-9、I-10、I-15）。

**I-17 初回発番の一意性と再開。** 準備標識、暫定発番記録、完了標識を順に永続化するまで、新しいリビジョンを外部公開しない。準備標識が有効なとき、その標識と矛盾する発番・保存履歴がなく、暫定記録が欠損または構文上有効な場合に限り、排他所有者が再開できる。暫定記録があるときはその値を下回らない。初回応答が失われても完了標識と有効な発番記録が残るときは発行済みとして扱う。

| 状態 | ディスク上の判定 | 次の操作 |
|---|---|---|
| `FRESH` | 発番記録・標識・旧版の一時発番ファイル・保存履歴の証拠がない。鍵や新形式の準備用一時ファイルが先に存在し得る | 所有者が準備標識を確定して初回発番を開始 |
| `INITIALIZING` | 新形式の準備標識があり、既知の発番・保存履歴と矛盾しない。公開済みの `last_rev` はない | 所有者が暫定記録と完了標識を確定してから初回発番を公開 |
| `HEALTHY` | 有効な発番記録。新形式では完了標識も同期済み。履歴と矛盾しない旧版の有効な発番記録も継続使用できる | 既知の最大値より大きな値を発番 |
| `MISSING` / `CORRUPTED` / `ROLLED_BACK` | 使用履歴や旧版の曖昧な痕跡と記録の欠損、破損、または既知値より小さい記録値 | 発番・再初期化・操作を拒否し保存領域を保全 |
