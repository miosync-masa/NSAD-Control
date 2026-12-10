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
- **未使用の新規保存領域**：発番標識（`state/.revision-initialized`・一時ファイル）・公開チェックポイント・確定済み自動保存のいずれも存在しない新規領域に限り、初回値 $0$ を払い出し、`state/.revision-initialized` および `state/revision.json` を `fsync`＋原子的置換で永続化する。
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
