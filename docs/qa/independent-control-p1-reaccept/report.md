# NSAD-Control Control-P1 独立差分再受入監査

**Control-P1 は NO-GO。** PR #15 の Major 3件は元の再現条件で解消した。現行の I-10 に対し、保存領域の作成を中断した後の復旧と、排他競合時の公開経路に残る Major 2件を両経路で再現した。MVP の従来の承認範囲は維持する。

| 項目 | 監査対象 |
| --- | --- |
| PR #14 修正版 | `1d57e7673878fdfcb3ea5af00e0d177afc6e1302` |
| 前回の候補と監査 | `66ab19528746f91662449ac80ccab3125ceaabba`、独立監査 PR #15 `92b8b07c015a348f7e9748563d44bda3ed563c11` |
| 独立環境 | AMD EPYC 9V74、Linux 6.18.64、Python 3.13.18。公開 META で CORE／Phase 2 の実選択を両経路で照合 |
| ストレージ | Linux overlayfs 上で実ファイル操作とプロセス障害試験、専用 tmpfs 上で実カーネルの容量枯渇と阻害所見 2件を再現 |
| 固定製品 | NSAD ソース宣言 `cc892877e63a3080b7bddf575c0b965f155cbbb3`、固定 wheel SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0` |
| 候補 CI | バックエンド・フロントエンドとも成功。 [CI run 48725667088](https://github.com/miosync-masa/NSAD-Control/actions/runs/48725667088) |

[候補 PR #14](https://github.com/miosync-masa/NSAD-Control/pull/14) · [前回監査 PR #15](https://github.com/miosync-masa/NSAD-Control/pull/15) · [機械可読結果](evidence.json)

## PR #15 の所見の再確認

| 所見 | Standard／実 Optimized | 根拠 |
| --- | --- | --- |
| CP1-M01 | PASS／PASS | 既存保存領域内で最初の `checkpoints/` 親同期が EIO。再保存では当該親が同期され 200、再起動後の復元も 200 |
| CP1-M02 | PASS／PASS | 自動保存の退避直後の実 SIGKILL 後、別プロセスで旧版全メンバーの SHA-256 を照合し、正規名への復元を確認 |
| CP1-M03 | PASS／PASS | 所有者は 409 で未確定保存を隔離。新所有者は一覧公開前に対象と親を同期し復元 200。継続 EIO の対照では公開なし、復元 409 |
| Minor／ハーネス | 解消 | 候補が追加した Ruff `I001` 3件はゼロ。CI と同じ `backend/` 起点では全件通過。ルートから明示設定を渡す実行では基準と同じ既存 11件。設計書の例外継承と B7 の 45秒起動待機も確認 |

独立監査 #15 の `durability.py` は既存ファイルを変更せず実行した。継続 EIO の対照は候補の B11 を両経路で再実行した。 [元の独立ハーネス](https://github.com/miosync-masa/NSAD-Control/blob/92b8b07c015a348f7e9748563d44bda3ed563c11/audit/control-p1-independent/durability.py)

## 受入阻害所見

### CP1-R01 — 保存領域ルートの親同期失敗を別プロセスで引き継げない

**Major · I-10／I-15。** 新規保存領域 `storage/` の `mkdir` に続く `fsync(storage.parent)` に EIO を注入した。プロセスは `INVALID_STORAGE_ROOT` で停止し、直後に SIGKILL した。VFS に空の `storage/` が残る状態で次のプロセスを起動すると、セッション開始と手動保存は 200。2番目のプロセスの起動から保存成功まで、`fsync(storage.parent)` は **0回**だった。

`_open_and_verify_storage_dir` は VFS 上にルートがある場合に作成経路を通らない。最初のプロセスの `_UNSYNCED_PARENTS` は引き継がれず、再確定処理のバリアも `storage/` から始まる。未同期だった親のリンク一つだけを落とすモデルでは、200 を返した手動保存の復元が 400 になった。通常の複数階層新規作成の対照は親を同期して成功した。リンク消失は明示したモデル操作で、物理電源断とは区別する。

**再受入条件**　新所有者は保存ルートの親エントリの耐久化を確認してから発番・保存成功を返す。親同期の失敗が継続する間は停止または非公開を維持する。 [ルート作成経路](../../../backend/nsad_control/persistence.py#L446) · [祖先同期](../../../backend/nsad_control/persistence.py#L233) · [起動時再確定](../../../backend/nsad_control/checkpoints.py#L338)

### CP1-R02 — 非所有プロセスが未確定保存を一覧に掲載する

**Major · I-10。** 正常な手動保存を一件作ったあと、二件目の `rename` と親 `fsync` の間で所有者を止め、競合バックエンドを別プロセスとして起動した。競合側は `STORAGE_LOCKED` を表示し、復元 POST は 409。一方、`GET /api/checkpoints` と `GET /api/session` の一覧には **未同期の二件目が掲載**された。その後、所有者に EIO を返すと、所有者自身は 409 と `PERSISTENCE_INDETERMINATE` に遷移し、二件目を一覧から除外した。

非所有プロセスの初期化は再確定を行わず、VFS 上の名前から一覧を構築する。所有者内の隔離集合はプロセス間で共有されない。受入条件は、非所有プロセスも、耐久化を確認できない保存を確定済み一覧に載せず、既存の書き込み禁止を維持すること。 [排他取得失敗時の経路](../../../backend/nsad_control/runner.py#L72) · [起動時の一覧構築](../../../backend/nsad_control/runner.py#L125) · [一覧 API](../../../backend/nsad_control/app.py#L187)

## 非回帰と範囲

- 保存・発番・停止を含む状態機械走査は両経路で各130遷移、不一致0。別プロセスで手動保存は row 700、台本保存は row 360 に復元し、WebSocket で観測 700／360件と操作ログ 4／2件を先頭から照合した。旧リビジョンの六操作は各409。MISSING の起動時／再検査失敗は全9操作が409で保存領域差分ゼロ。実 Chromium の MISSING／STORAGE_LOCKED では操作無効、POST 0件。前方シークとバッチ再生の並行公開スナップショットも一致した。
- 独立数値オラクルは両経路で各7シナリオ、7,707レコード、92,445比較、不一致0。Stage 2 の作業数と判定値を区別した6件の照合も維持した。 実 Chromium は両経路で7/7シナリオ、Stage 2 遡及6行、画面エラー0。バックエンドは両経路で123/123、フロントエンドは7/7とビルド成功。
- 提出ハーネスは両経路で 13/13 境界、7/7 プロセス間排他に合格。電源断モデルは各 246 境界から 492 像を生成し、重複を除いた 19 状態を起動、8件の復元、3件の確定マイルストーンを検証した。
- 6 MiB の Docker 専用 tmpfs で実カーネルの ENOSPC を両経路で発生させ、保存 503、既存保存の保全、容量解放後の復元と再保存を確認した。元のハーネスの `unshare` は `/proc/self/uid_map` が読み取り専用のため内蔵の実 ENOSPC 条件だけ実行できず、同じ試験本体を Docker で再実行した。
- 差分比較で固定ピン、依存ロック、観測アダプター、UI、既存 MVP 試験および監査証拠の不変を確認した。wheel 実ファイルの SHA-256 再計算と、インストール済み RECORD 84件の照合が一致した。
- 実 ext4 マウントでの独立追試と物理電源断は未実施。開発側の ext4 結果を提出証拠として参照した。独立実行のファイルシステムとモデルの結果を区別する。

[再現手順とコード](../../../audit/control-p1-reaccept/README.md)
