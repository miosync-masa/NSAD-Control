# PR #8（fcccdb2）再受入監査の実行手順

対象は `fcccdb22c8ea959ad442d290da02fc57f86ff915`、前回監査対象は `7c72fc9c93791b5463acccb1a294623fa1cbf39c`。数値比較の基準は `a102b11e05c1d615e3d07041467a7640fc89b54d`。作業ツリーを分け、各製品のREADMEどおりにセットアップする。使用した環境はPython 3.13.18、Node 22.24.0、固定NSAD wheel。

| 変数 | 作業ツリーまたは出力先 |
|---|---|
| `PR2` | PR #2の `d271efc0d139476f11804276313680c859fc0e6b`。基準製品と同じソース、公開APIのオラクル、独立プロセス起動ヘルパー。 |
| `PR4` | PR #4の `e22db740e05552984e2a27495a408e388122c0ae`。数値・Chromiumハーネス。 |
| `PR7` | PR #7の `5973ed54634269ca93b4292b11d75a452d67069d`。台本保存の復元ハーネス。 |
| `PR9` | PR #9の `54242de3ae4cdab9f69f4d18f93cbfc0ab1a3d8d`。発番ファイルの単回欠損ハーネス。 |
| `OUT` | 結果を保存する一時ディレクトリの絶対パス。 |

`Standard` と `Optimized` の両方で実行する。実Optimizedの受入ではCORE・Phase 2双方の実経路を確認する。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
route=Standard
export NSAD_GATE1_PATH=$route
.venv/bin/pytest -q
(cd frontend && npm test)
.venv/bin/python scripts/qa2_state_machine_scan.py "$OUT/scan-$route.json"
.venv/bin/python "$PR9/audit/state-model-recheck/revision_recovery.py" \
  "$PR2/audit/mvp/operations.py" "$route" "$OUT/original-$route.json"
.venv/bin/python "$PR7/audit/control-log-recheck/probe.py" \
  "$PR2/audit/mvp/operations.py" "$route" "$OUT/pr7-$route.json"
.venv/bin/python audit/reaccept-pr8/repeated_loss.py "$PR2/audit/mvp/operations.py" \
  "$PR9/audit/state-model-recheck/revision_recovery.py" "$route" "$OUT/repeat-$route.json"
```

追加ハーネスでは、行20で製品が作った同じチェックポイントを、発番ファイルを失う2回のプロセス再起動を挟んで復元する。一時保存領域の封印鍵ファイルに現在時刻の1時間先の `mtime` を設定した条件と、通常時刻の対照を比較する。変更するのは独立ハーネスの一時領域にあるカウンタファイルの有無と鍵の更新時刻だけ。チェックポイント・鍵の内容とOSの時計は元の値を使う。復元したRESTのタイムラインと、旧カーソルで再接続したWebSocketのタイムラインを照合する。ハーネス終了コード0は証拠採取完了を表す。

数値基準と候補を別のループバックポート・一時保存領域で起動し、PR #4の `matrix.py` と `browser.cjs` を無変更で実行する。 [PR #4の再実行手順](https://github.com/miosync-masa/NSAD-Control/blob/e22db740e05552984e2a27495a408e388122c0ae/audit/reaudit/README.md)

[独立監査報告](../../docs/qa/independent-fcccdb2-reaccept/report.md) · [機械可読記録](../../docs/qa/independent-fcccdb2-reaccept/evidence.json)
