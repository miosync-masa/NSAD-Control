# API 接続仕様（NSAD-Control backend ↔ frontend）

* 既定のバインド：`127.0.0.1:8765`（`--host/--port` または `NSAD_CONTROL_HOST/PORT`）。
  **ループバック以外（`0.0.0.0`, `::`, LAN アドレス, ホスト名）へのバインドは起動時に拒否する（終了コード 2）。**
  初版には認証・認可が無いため、共有ネットワークへの公開は行わない。
* **ローカル専用境界（REST と WebSocket で同一）**：次のいずれかに当たる接続は 403（WebSocket はハンドシェイクを
  403 で拒否、close code 1008）。① 接続元がループバックでない ② `Host` ヘッダがループバック名でない
  （DNS リバインディング対策） ③ `Origin` ヘッダがあり、自オリジン（`http://<Host>`）または開発用の
  `http://127.0.0.1:5173` / `http://localhost:5173` でない。`Origin` の無いローカルのスクリプトは①②で足りる。
* すべての JSON は厳格 JSON（`allow_nan=False`）。数値が無いときは `null` で、その理由は隣接する状態フィールド
  （`status`, `kind`, `observable`, `hold`, `stage2_evaluations` など）が表す。**`null` を 0 とみなしてはならない。**
* モード：`DEMO_SHADOW`。制御出力は無い（`control_outputs: "none"`）。

## REST

| Method | Path | 説明 | エラー |
|---|---|---|---|
| GET | `/api/health` | `server` 情報（`boot_id`, `pid`, `process_started_utc`, `restart_allowed`） | — |
| GET | `/api/system` | `server`, `revision_state`（発番・所有権・永続化健全性）, `storage_state`（排他所有権状態）, `nsad`（由来検証）, `scenarios`, `default_scenario` | — |
| GET | `/api/session` | 状態 `Status`（`revision_state`・`storage_state` を含む、下記） | — |
| GET | `/api/session/meta` | セッションのメタ情報 `Meta` | 409 セッションなし |
| POST | `/api/session/start` | `{"scenario": id}` 所有権・発番記録検査→由来検証→参照学習→新セッション（エポック 0） | 404 不明シナリオ / 409 非所有・発番不信・永続化不確定・由来不一致 / 503 永続化中断（`ABORTED`） |
| POST | `/api/session/play` | `{"speed"?: number, "session_id"?: id, "rev"?: n}` | 409 |
| POST | `/api/session/pause` | `{"session_id"?: id, "rev"?: n}`（本文省略可） | 409 |
| POST | `/api/session/speed` | `{"speed": 1\|2\|4\|8\|16\|32\|64\|0, "session_id"?: id, "rev"?: n}`（0 = MAX） | 400 / 409 |
| POST | `/api/session/seek` | `{"row": n, "session_id"?: id, "rev"?: n}` 状態復元＋再演算。応答 `seek: {method, from, to, recomputed_rows, restored_row}` | 409 / 503 発番永続化中断（`ABORTED`、セッション無変更） |
| POST | `/api/session/comm-loss` | `{"active": bool, "session_id"?: id, "rev"?: n}` 現在行からの受信途絶を模擬／復旧 | 409 |
| GET | `/api/session/records?start=&end=` | タイムライン行の範囲取得 | 409 |
| GET | `/api/session/control-log` | 制御ログ（操作・保存・復元・連続性検査） | 409 |
| GET | `/api/checkpoints` | 保存済みチェックポイント（永続化確定済みの信頼済みローカル保存のみ） | — |
| POST | `/api/checkpoints` | `{"session_id"?: id, "rev"?: n}` 現在位置で保存（一つの永続化トランザクション、下記） | 400 終了済み / 409 非所有・発番不信・結果不確定（`INDETERMINATE`） / 503 `rename` 前 I/O 中断（`ABORTED`） |
| POST | `/api/checkpoints/{id}/restore` | 所有権・発番記録検査→由来検証→必要時に公開ビューを再構築→受理検査（下記）→稼働セッションと交換 | 400 受理拒否 / 409 非所有・発番不信・由来不一致 / 503 ビュー再構築または発番の永続化中断 |
| POST | `/api/system/restart` | 排他リースを明示解放してプロセスを `os.execv` で置換（`restart_allowed` 時のみ） | 403 / 409 非所有・発番記録不信・永続化不確定 |
| GET | `/api/export/records.jsonl` | 観測ログ（1 行 1 JSON、タイムライン全行） | 409 |
| GET | `/api/export/events.jsonl` | エンジン・前処理・制御イベント（返却行・壁時計・エポック付き） | 409 |

`seek.method`: `none` / `forward_recompute` / `checkpoint_restore_and_recompute` / `epoch_start_full_replay`。

### 操作対象・単一書き込み所有権・発番記録・永続化の整合（QA #2 M03 / I-3 / Control-P1 I-9〜I-15）

* 操作対象のセッションはロック内で確定する。本文の `session_id` が現在のセッションと異なれば **409**
  （差し替え直前の画面から出た操作を新しいセッションに適用しない）。`session_id` 省略時は、ロック取得時点の
  現在セッションが対象（差し替え前のセッションを保存することはない）。
* 本文の `rev` が現在のセッションのリビジョンと異なれば **409**（再監査 M03）。同じセッションでも、後方シークや
  復元でタイムラインが書き換わった後に、古い画面から出た操作（速度変更・保存など）を現在の状態に適用しない。
  `rev` 省略時は従来どおり検査しない（既存クライアント互換）。フロントエンドは常に `session_id` と、受信済みなら `rev` を送る。
* **単一書き込み所有権ゲート（Control-P1 I-9 / D-29）**：起動時はまず保存領域ルートディレクトリの FD に対して OS レベルの非ブロッキング排他ロック `flock(LOCK_EX | LOCK_NB)`（`StorageLease`）を取得し、排他保持下で発番記録の検査と起動メンテナンスを実行する。別プロセスが既に所有している場合（シンボリックリンク・別名パス経由を含む）は `STORAGE_LOCKED`、稼働中にルートディレクトリ inode の差し替えが検知された場合は `OWNERSHIP_LOST` として、`storage_state` および `revision_state`（`healthy = false`）に理由を公開し、保存領域を一切変更せず全変更 POST 操作を **409** で拒否する。
* **発番記録ゲート（I-3 / D-26 / D-27）**：排他取得後の読み取り検査で発番記録が信頼できる（`revision_state.healthy = true`）と判定された場合にのみステージング掃除と封印鍵の準備・破損鍵退避を実行する。使用済みの保存領域で `state/revision.json` の欠損（`MISSING`）・破損（`CORRUPTED`）・
  検出可能な巻き戻り（`ROLLED_BACK`）がある場合、時刻や `mtime` から番号を作らず、`revision_state.healthy = false` と復旧不能理由
  `revision_state.reason` を `GET /api/system`・`GET /api/session`・WebSocket `status` に公開し、すべての変更 POST 操作を **409** で拒否する。
  停止状態では保存領域内での作成・削除・移動を一切行わず、既存の保存物・封印鍵（破損鍵を含む）・一時ファイルをそのまま残す。
* `revision_state.status = INITIALIZING` は、所有者が有効な準備標識で初回発番の中断を確認した状態を表す。`last_rev` は `null`。初回値は準備標識・記録・完了標識の同期後にだけ外部へ公開する。
* **永続化トランザクションと結果不確定停止（Control-P1 I-10 / D-28）**：ディレクトリ `fsync` のエラー抑制は行わず、新規作成した祖先ディレクトリ・全メンバーファイル・ステージングディレクトリ・公開先親ディレクトリのすべてを `fsync` する。公開 `rename` / `replace` より前の I/O 失敗（`ABORTED`）ではステージングを除去して既存保存と稼働セッションを無傷に保ち **503** を返す。公開 `rename` / `replace` 成立後に親ディレクトリ `fsync` が失敗した場合（`INDETERMINATE`）は保存成功（200）として通知せず、当該未確定保存を公開一覧から除外したうえで `PERSISTENCE_INDETERMINATE` 停止状態へ遷移し、当該操作および以後の全変更 POST 操作を **409** で拒否する。
* `GET /api/session` と WebSocket の `status` は、ロック内で各操作の完了時に公開したスナップショットを返す。
  シーク等の実行途中の位置は見えない。

### 由来ゲート（QA #2 M08）

開始・復元の前に NSAD の由来を測り直す（PEP 610 の wheel SHA-256 とピン、RECORD の全ファイル再ハッシュ）。
`VERIFIED` 以外なら 409 で拒否し、`detail` に `provenance_status`, `installed_files`, `wheel_sha256_matches_pin`
を返す。**拒否しても稼働中のセッション・再生状態は変わらない。** 診断は `GET /api/system` の `nsad`。

### チェックポイントの保存と受理（QA #2 C01 / M02）

* 保存は隠しステージングディレクトリ（`.<id>.staging-*`、ID としては無効な名前）に全メンバーとマニフェストを書き、
  fsync 後に改名する。中断した保存は一覧にも復元にも現れず、健全な起動時に削除される。
* 公開一覧のビューは耐久台帳から派生する。稼働中にビューが失われても、健全な台帳の ID を保持して次回保存時に再構築する。復元の前にも健全な所有者が必要に応じて再構築する。台帳の欠損・破損をビューで代用しない。台帳を信頼できず稼働中の保存が中断された場合は 503。起動時に破損台帳を検出した場合は `STORAGE_IO_ERROR` で停止する。
* マニフェスト形式 `nsad_control_checkpoint_v3`（再監査で v2 から更新。v1 / v2 は受理しない）。必須：`files` が厳密に
  `core.ckpt, phase2.ckpt, rates.pkl, adapter.json, timeline.jsonl, control.jsonl` で、各 `sha256`, `bytes`
  （エンジン 2 本は `nsad_payload_sha256` も）を持つこと、`nsad.wheel_sha256` / `source_commit`、`state`（各メンバーの自己申告位置）、
  `seal`。`files` の各項目がオブジェクトでなければ拒否（再監査 M02：従来は HTTP 500）。ディレクトリに余分なファイルがあっても拒否。
* **封印 `seal`**（再監査 C01）：`{"algorithm": "hmac-sha256", "key_id", "mac"}`。`seal` を除くマニフェスト全体
  （各メンバーの `sha256`・`bytes`・`nsad_payload_sha256` を含む）の正規化 JSON に対する HMAC-SHA256。鍵は保存領域の
  `state/checkpoint-seal.key`（32 バイト、0600、チェックポイントには含めない）。鍵は健全な起動時（無ければ初回保存時）に、一時名で書き込み・fsync してから最終名へハードリンクで公開する（独立再々監査；発番記録不信の停止状態では鍵の作成・退避・一時ファイル削除を行わない）。作成途中で強制終了しても最終名に不完全な鍵は現れず、一時ファイルは次の健全な起動で削除される。最終名の鍵が壊れていれば健全な起動時に `.damaged-*` へ退避して作り直す（保存は再開できるが、旧鍵で封印した保存は拒否されたまま）。復元側は鍵を作らない：鍵が無い・壊れている保存領域のチェックポイントは 400。別の保存からメンバーと
  その検証項目を一緒に持ち込む、保存後に項目を書き換える、のいずれも封印の不一致で 400。pickle を開く前に検査する。
* **NSAD ペイロード**（再監査 M02）：`core.ckpt` / `phase2.ckpt` の外装を読み、`sha256(payload_bytes)`・外装の `sha256`・
  マニフェストの `nsad_payload_sha256` の 3 つが一致しなければ 400。
* 受理検査中に内容が不正形式（型・欠落・pickle 破損等）と判明した場合も、すべて受理拒否（400）として返す。
* 受理検査（すべて稼働セッションを変更する前）：① マニフェスト構造 ② NSAD 同一性（検証済み・ピン・導入 wheel・コミットの一致）
  ③ 配備マニフェスト ④ 各メンバーのサイズと SHA-256 ⑤ モデル同一性（マニフェストと、この配備が学習する参照の両方と一致）
  ⑥ **位置の相互整合**：前処理（`get_state()` の `last_id`・時刻・直前フレーム・途絶保留）、両エンジン
  （`operational_summary()` の `last_frame_id`・`last_timestamp`・`cumulative_valid_frames`・`n_comm_loss_events`、
  Phase 2 の `last_context_tag`・台帳）、有効観測時計の全エントリ、タイムライン（行番号・種別・入力フレーム・エポック）、
  途絶計画が同一の入力位置を指すこと。制御ログは疎な操作履歴として後方シーク前の旧リビジョンの記録も保持するため、
  [`docs/state_transition_model.md`](state_transition_model.md) の不変条件（I-4〜I-6）として検査する：空でなく先頭が当該シナリオの
  `session_started`（`row == 0`）であり、番号が欠けず、リビジョンは非負で戻らず保存時のリビジョンを超えず、同一リビジョン内で行が戻らないこと。
  現在リビジョン（`entry.rev == manifest.rev`）の記録は 0 件でもよく（後方シークの再演算途中で発生する台本保存など）、存在する場合はすべて
  保存位置以下（`0 <= entry.row <= next_row`）であること。過去リビジョン（`entry.rev < manifest.rev`）の記録は保存位置による制約を受けず、
  旧リビジョンでの有限終端到達時（`rows + 1`）を含む `0 <= entry.row <= rows + 1` を満たせばよい（D-23・D-24）。個々のファイルハッシュが正しくても、別位置のメンバーが混ざれば 400。
  ⑦ **履歴の整合**（再監査 C01）：各エンジンの `get_state_dict()` が持つ自分の履歴の集計 — 状態別処理件数 `op_counts`、
  累積台帳 `cusum_state.frozen_cum_ledger`、累積 Stage 2／監査計算件数、リアルタイム／遡及ライフサイクルの診断数・通知数 —
  がタイムラインの各行・各イベントから数えた値と一致すること。同じ行で保存した別シナリオのエンジン状態は、位置や時刻が
  一致しても履歴が一致しないため、封印を作り直されても 400。
  ⑧ **同一ストリームの再演算照合**（独立再々監査 C01）：固定の入力ストリームと途絶計画を、同じ配備・参照で行 0 から
  保存位置まで再演算し、復元した状態（両エンジンの `get_state_dict()` 全体、前処理の状態、有効観測時計）とビット単位で、
  タイムラインの各行と（壁時計・遅延を除き）完全一致することを要求する。集計値が偶然一致する別系列の状態（例：row 3）も、
  鍵を持つ者が封印を作り直した保存も、ここで 400。NSAD は同じ入力順（1 行チャンク）で決定的なので、正規の保存は必ず一致する。
  所要時間は保存位置までの再演算分（本ホストで full_tour 終端付近の保存でも数秒）。
* 受理順：構造 → メンバーのサイズと SHA-256 → 封印 → NSAD 同一性 → 配備 → NSAD ペイロード → 読込 → モデル同一性 → 位置 → 履歴
  → 再演算照合。
* シークの基点にする自動チェックポイントは、このプロセスが保存時にメモリ上に保持した状態指紋と、読み出した状態が
  ビット単位で一致するものだけを使う（保存領域の改変・再封印では一致させられない）。前のプロセスが残した自動保存は使わず、
  エポック先頭から再演算する。
* 行の処理中の保存（台本・自動）が失敗しても行の処理は取り消さず、制御ログに `checkpoint_save_failed` /
  `auto_checkpoint_failed` を記録して続行する。手動保存・シークが失敗した場合も、公開状態（`GET /api/session`）は
  タイムラインと同じ位置を示す。
* シークに使う自動チェックポイントも同じ検査を通す。通らなければ使わず（制御ログ `auto_checkpoint_rejected`）、
  より古い基点またはエポック先頭から再演算する。

## WebSocket `/ws`

クエリ：`session`（既知のセッション ID）, `rev`（既知のリビジョン, 初回 -1）, `cursor`（受信済み行数）,
`control`（受信済み制御ログ件数）。サーバはカーソルから順に送るだけで、**接続や再接続が処理を起動することはない**。

リビジョンは保存領域ごとに `fsync` 永続化したカウンタ（`state/revision.json`）から払い出し、**同じ値を二度使わない**（新セッション・復元・後方シークのたびに増加、
プロセス再起動後も健全な発番記録から継続。未使用の新規保存領域では MVP と同じく 0 から始まり、使用済みの保存領域で発番記録が欠損・破損・巻き戻りしている場合は新しい番号を発行せず操作を受け付けない）。クライアントの `rev` が現在のセッションオブジェクトの払い出したものでなければ
（同じチェックポイントの再復元、別プロセス、未知の値）、行も制御ログも保持させず全件を再送する（QA #2 M01、D-26）。

| `type` | 内容 |
|---|---|
| `hello` | `server`（`boot_id` が変わっていればバックエンド再起動） |
| `session` | セッションが変わった／無くなった：`session`（`describe()` または `null`）, `meta`。クライアントは全消去 |
| `reset` | 後方シーク・復元で過去が書き換わった：`rev`, `keep_until`（この行未満は保持、以降は再送される）, `control_keep_until`（制御ログの保持件数）, `session`, `meta`。復元では両方 0 |
| `records` | `rev`, `start`（最初の行番号）, `records[]`（最大 240 行/メッセージ）。`start` は必ずクライアントの行数以下。超えていたらギャップとして再購読する |
| `control` | `entries[]` 制御ログの追記分 |
| `status` | `Status`（変化時と 1 秒ごと） |

## タイムライン行 `TimelineRecord`

全入力行が必ず 1 レコードになる（`seq == row`）。

| field | 説明 |
|---|---|
| `row`, `seq` | 入力行番号（0 起点） |
| `kind` | `frame`（受信・処理済み）/ `lost`（未受信）/ `end`（有限終端。`events` に flush 結果） |
| `origin` | `synthetic` または実データの識別子（常に表示） |
| `epoch_id` | 統合側エポック |
| `returned_wall_utc` | 結果が返った壁時計 |
| `frame_id`, `timestamp`, `tag` | 元 frame ID・入力時刻・指令タグ（`lost` では `null`、`expected_timestamp` と `rows_silent` を持つ） |
| `raw`, `engine_input` | 生値、エンジン入力（積算計は率に変換後） |
| `preprocessor` | `observable`, `counter_reset[]` |
| `core`, `phase2` | `EngineView`（下記） |
| `latency_ms` | エンジンごとの処理時間 |
| `events[]` | この行で返ったイベント |
| `tag_supported`, `rows_since_supported_switch`, `in_transition_window` | 表示上の区分（エンジン判定ではない） |

`EngineView`: `status`（エンジンの運用状態そのもの）, `observable`, `hold`, `normal_confirmed`,
`valid_index`（内部有効観測指数, 未加算なら `null`）, `gate1{score, binary, unknown, regime, severity_margin, state,
scorers{jump,gradual,drift,reconstruction,kernel,structural}}`, `gate2{stage1_ratio, stage2_ratio, realtime_ratio,
flagged, stage2_flagged, audit_flagged, stabilized_regime, dominant_sensor, dominant_sign, stage2_evaluations,
audit_evaluations}`, `ledger`, `in_candidate_episode`, `in_notification_hold`。
観測不能・HOLD 行では、エンジンが埋める既定値（NaN, −1, False）を `null` にして返す。

### イベント

| `type` | 主なフィールド |
|---|---|
| `episode` | `engine`, `channel`（`realtime`/`retrospective`）, `key`, `start`/`end`（4 時計）, `diagnosis_available`, `record`（`DiagnosedEpisode` 全体, `spatial_verdict` を含む） |
| `decision` | 同上 + `notification`（通知フレームの 4 時計）, `emits_notification`, `record`（`LifecycleDecision`） |
| `retrospective_span` | 遡及 Stage 2 区間の比と判定 |
| `comm_loss` | `origin`（`preprocessor`/`core`/`phase2`）, `form`（`explicit_notification` / `recovery_row`）, `raw` |
| `incident` | 同一ウォーターマークで相関したインシデントの現在値（件数の分母にフレーム数を使わない） |
| `tag_switch` | 指令タグ切替（`from`, `to`, `supported`） |

4 時計 = `{valid_index, frame_id, timestamp, row}`。`valid_index` から `frame_id`/`timestamp`/`row` への対応は
統合側の `ValidClock` が、エンジンの `cumulative_valid_frames` との一致を毎行検査したうえで与える。
