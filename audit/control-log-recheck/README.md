# PR #3（5905371）の独立再監査を再実行する

対象は `59053718656eee7bff8841bb4628e177795a8bc0`、前回候補は `0fa389fc07fa4aa858161820ae7c19b6cc06b931`、数値基準は `a102b11e05c1d615e3d07041467a7640fc89b54d`。製品READMEに従って、対象・前回候補・数値基準を別の作業ツリーと仮想環境に用意する。使用したPythonは3.13.18、Nodeは22.24.0。

| 変数 | 作業ツリーまたは保存先 |
|---|---|
| `PR2` | PR #2 の `d271efc0d139476f11804276313680c859fc0e6b`。製品は数値基準と同一。公開APIを直接呼ぶオラクルとプロセス起動ヘルパーを使用する。 |
| `PR4` | PR #4 の `e22db740e05552984e2a27495a408e388122c0ae`。数値行列とChromiumのハーネス。 |
| `PR6` | PR #6 の `4d40f32d119d75558f5c38270a899d7ea1843783`。前回のシーク再現と互換差分の記録。 |
| `PREVIOUS` | 前回候補 `0fa389f` を導入した製品作業ツリー。 |
| `OUT` | 結果用に用意した一時ディレクトリの絶対パス。 |

以下のコマンドを対象作業ツリーで実行する。`route` を `Standard` と `Optimized` に変えて繰り返す。実Optimizedの受入にはCORE・Phase 2の実選択の一致を要求する。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
route=Standard
export NSAD_GATE1_PATH=$route
NSAD_CONTROL_DEV=1 scripts/setup.sh
.venv/bin/pytest -q
(cd frontend && npm test)
.venv/bin/python scripts/qa2_rewind_scan.py "$OUT/scan-rewind-$route.json"
.venv/bin/python scripts/qa2_replay_scan.py 61 "$OUT/scan-forward-$route.json"
.venv/bin/python "$PR6/audit/replay-recheck/probe_rewind.py" "$route" "$OUT/manual-$route.json"
.venv/bin/python audit/control-log-recheck/probe.py "$PR2/audit/mvp/operations.py" "$route" "$OUT/target-$route.json"
"$PREVIOUS/.venv/bin/python" audit/control-log-recheck/probe.py "$PR2/audit/mvp/operations.py" "$route" "$OUT/old-$route.json"
```

追加ハーネスには正常運転の手動保存と `checkpoint_restart` の台本自動保存がある。後者は行360の初回台本保存を復元し、行700まで進め、行380へ戻る。シーク中に行360へ達したときの台本保存を調べる。公開一覧を同期するために手動保存を呼ぶが、照合対象はシーク処理中に生成された台本保存。保存物から制御ログを読み取る箇所はあるが、変更は行わない。

それぞれ同一プロセスとSIGKILL後の新しいプロセスで復元を要求する。新しいプロセスではPythonハッシュシードを変更し、別の稼働セッションを開始してから復元を要求する。復元成功では保存位置までの観測・操作履歴と継続観測を比較し、拒否では稼働セッションが変化しないことを照合する。コードの正常終了は証拠採取完了を示す。合否はレポートとJSONを参照。

数値基準と候補を前回監査と同様に別のポート・一時保存領域で実行し、`matrix.py` と `browser.cjs` を無変更で使う。前回の結果との比較にも同じハーネスを使う。C01の行3混在と鍵作成中断は前回の手順を適用し、4行の互換差分付き `closure.py` で再実行する。 [前回の再実行手順](https://github.com/miosync-masa/NSAD-Control/blob/4d40f32d119d75558f5c38270a899d7ea1843783/audit/replay-recheck/README.md)

[独立監査報告](../../docs/qa/independent-control-log-recheck/report.md) · [機械可読記録](../../docs/qa/independent-control-log-recheck/evidence.json)
