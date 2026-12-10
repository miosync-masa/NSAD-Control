# PR #8（7c72fc9）の独立再監査を再実行する

対象は `7c72fc9c93791b5463acccb1a294623fa1cbf39c`。前回候補は `59053718656eee7bff8841bb4628e177795a8bc0`。数値基準は `a102b11e05c1d615e3d07041467a7640fc89b54d`。候補と数値基準は、それぞれ独立した作業ツリーで製品READMEどおりにセットアップする。Python 3.13.18、Node 22.24.0、固定NSAD wheelを使用した。

| 変数 | 作業ツリーまたは出力先 |
|---|---|
| `PR2` | PR #2の `d271efc0d139476f11804276313680c859fc0e6b`。基準製品と同じソース、公開APIオラクル、独立プロセス起動ヘルパーを使用する。 |
| `PR4` | PR #4の `e22db740e05552984e2a27495a408e388122c0ae`。数値・Chromiumハーネス。 |
| `PR7` | PR #7の `5973ed54634269ca93b4292b11d75a452d67069d`。前回の手動・台本保存の復元ハーネス。 |
| `OUT` | 結果を書き出す一時ディレクトリの絶対パス。 |

対象作業ツリーで下記を実行する。別の使い捨て保存領域で `Standard` と `Optimized` の両方を試す。実Optimizedの判定にはCORE・Phase 2双方の実選択を照合する。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
route=Standard
export NSAD_GATE1_PATH=$route
.venv/bin/pytest -q
(cd frontend && npm test)
.venv/bin/python scripts/qa2_state_machine_scan.py "$OUT/scan-$route.json"
.venv/bin/python "$PR7/audit/control-log-recheck/probe.py" \
  "$PR2/audit/mvp/operations.py" "$route" "$OUT/pr7-$route.json"
.venv/bin/python audit/state-model-recheck/publication.py "$route" "$OUT/publication-$route.json"
.venv/bin/python audit/state-model-recheck/revision_recovery.py \
  "$PR2/audit/mvp/operations.py" "$route" "$OUT/revision-$route.json"
```

`publication.py` は台本保存が発生する前方・後方シークの直後に、シークの応答と2つの公開一覧を照合する。`revision_recovery.py` は発番ファイルを保持した対照と、SIGKILL後に一時保存領域の `state/revision.json` だけを取り除いた場合を比較する。発行済みリビジョンに実際に対応した接続位置と、復元後のタイムラインの差を観測する。チェックポイントと封印鍵は両ケースとも製品が生成したものを使用する。終了コード0は証拠採取完了を表す。

数値オラクルとChromiumは、基準と候補を別のループバックポート・別の保存領域で起動し、PR #4の `matrix.py` と `browser.cjs` を無変更で実行する。C01の行3混在と封印鍵の初回作成中断の再試験には、PR #6と同じ4行の互換差分を適用したPR #5の `closure.py` を使う。 [PR #4の再実行手順](https://github.com/miosync-masa/NSAD-Control/blob/e22db740e05552984e2a27495a408e388122c0ae/audit/reaudit/README.md) · [PR #6の再実行手順](https://github.com/miosync-masa/NSAD-Control/blob/4d40f32d119d75558f5c38270a899d7ea1843783/audit/replay-recheck/README.md)

[監査報告](../../docs/qa/independent-state-model-recheck/report.md) · [機械可読記録](../../docs/qa/independent-state-model-recheck/evidence.json)
