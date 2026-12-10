# API 接続仕様（NSAD-Control backend ↔ frontend）

* 既定のバインド：`127.0.0.1:8765`（`--host/--port` または `NSAD_CONTROL_HOST/PORT`）。
* すべての JSON は厳格 JSON（`allow_nan=False`）。数値が無いときは `null` で、その理由は隣接する状態フィールド
  （`status`, `kind`, `observable`, `hold`, `stage2_evaluations` など）が表す。**`null` を 0 とみなしてはならない。**
* モード：`DEMO_SHADOW`。制御出力は無い（`control_outputs: "none"`）。

## REST

| Method | Path | 説明 | エラー |
|---|---|---|---|
| GET | `/api/health` | `server` 情報（`boot_id`, `pid`, `process_started_utc`, `restart_allowed`） | — |
| GET | `/api/system` | `server`, `nsad`（由来検証）, `scenarios`, `default_scenario` | — |
| GET | `/api/session` | 状態 `Status`（下記） | — |
| GET | `/api/session/meta` | セッションのメタ情報 `Meta` | 409 セッションなし |
| POST | `/api/session/start` | `{"scenario": id}` 参照学習→新セッション（エポック 0） | 404 不明シナリオ |
| POST | `/api/session/play` | `{"speed"?: number}` | 409 |
| POST | `/api/session/pause` | — | 409 |
| POST | `/api/session/speed` | `{"speed": 1\|2\|4\|8\|16\|32\|64\|0}`（0 = MAX） | 400 / 409 |
| POST | `/api/session/seek` | `{"row": n}` 状態復元＋再演算。応答 `seek: {method, from, to, recomputed_rows, restored_row}` | 409 |
| POST | `/api/session/comm-loss` | `{"active": bool}` 現在行からの受信途絶を模擬／復旧 | 409 |
| GET | `/api/session/records?start=&end=` | タイムライン行の範囲取得 | 409 |
| GET | `/api/session/control-log` | 制御ログ（操作・保存・復元・連続性検査） | 409 |
| GET | `/api/checkpoints` | 保存済みチェックポイント（信頼済みローカル保存のみ） | — |
| POST | `/api/checkpoints` | 現在位置で保存 | 400 終了済み / 409 |
| POST | `/api/checkpoints/{id}/restore` | ID 検証→ハッシュ照合→読み込み | 400 |
| POST | `/api/system/restart` | プロセスを `os.execv` で置換（`restart_allowed` 時のみ） | 403 |
| GET | `/api/export/records.jsonl` | 観測ログ（1 行 1 JSON、タイムライン全行） | 409 |
| GET | `/api/export/events.jsonl` | エンジン・前処理・制御イベント（返却行・壁時計・エポック付き） | 409 |

`seek.method`: `none` / `forward_recompute` / `checkpoint_restore_and_recompute` / `epoch_start_full_replay`。

## WebSocket `/ws`

クエリ：`session`（既知のセッション ID）, `rev`（既知のリビジョン, 初回 -1）, `cursor`（受信済み行数）,
`control`（受信済み制御ログ件数）。サーバはカーソルから順に送るだけで、**接続や再接続が処理を起動することはない**。

| `type` | 内容 |
|---|---|
| `hello` | `server`（`boot_id` が変わっていればバックエンド再起動） |
| `session` | セッションが変わった／無くなった：`session`（`describe()` または `null`）, `meta`。クライアントは全消去 |
| `reset` | 後方シーク・復元で過去が書き換わった：`rev`, `keep_until`（この行未満は保持、以降は再送される）, `meta` |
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
