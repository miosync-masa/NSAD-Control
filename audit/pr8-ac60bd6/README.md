# PR #8（ac60bd6）の差分監査を再実行する

対象は `ac60bd6521234658aa6968a60076076d1d43ea7f`。差分基準は監査 #11 の対象 `556b3469a99cdfded239f9fb8316477153816364`。候補作業ツリーで製品READMEの手順を実行する。

使用した環境はAMD EPYC 9V74、Python 3.13.18、Node 22.24.0、Chromium 156。 `PR2` は [d271efcの作業ツリー](https://github.com/miosync-masa/NSAD-Control/tree/d271efc0d139476f11804276313680c859fc0e6b)、`PR11` は [985c7daの作業ツリー](https://github.com/miosync-masa/NSAD-Control/tree/985c7dacdb162ff1a0296dd0c38cc1822961cee0)。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export QA_CHROMIUM=/usr/bin/chromium
export QA_PUPPETEER=/absolute/path/to/node_modules/puppeteer
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH=$route
  .venv/bin/python "$PR11/audit/pr8-556b346/probe.py" "$PR2/audit/mvp/operations.py" \
    "$route" "$out/previous-$route.json"
  .venv/bin/python audit/pr8-ac60bd6/startup_order.py "$route" "$out/startup-$route.json"
  .venv/bin/pytest -o addopts='' -q backend/tests/test_checkpoint_acceptance.py \
    backend/tests/test_state_machine_properties.py backend/tests/test_sync_and_access.py \
    -k 'revision or scripted_checkpoint_created_mid_backward_seek or stop_mode_startup or damaged_key'
done
```

PR #11 のハーネスは無変更で使う。修正後の複合障害で前回の鍵置換が消えたこと、実ブラウザの停止表示、健全時の別プロセス復元と再同期を記録する。

追加ハーネスは監査専用の一時保存領域で、起動前からの欠損、起動時の再検査直前に失うケース、発番記録が健全な対照を比較する。Pythonの呼び出しトレースから、`cleanup_temporaries()` の呼び出し直前に一時領域の発番ファイルを1回削除する。本来のメソッドと判定ロジックをそのまま動かす。比較開始点はファイル削除の直後とし、ハーネスが削除した発番ファイルを製品による変更と区別する。ファイルとディレクトリのパス・inode・モード・mtime、およびファイルのハッシュと長さを照合する。読み取りに伴うatimeは比較項目から除く。終了コード0は証拠採取完了を示す。

[独立監査報告](../../docs/qa/independent-ac60bd6/report.md) · [機械可読記録](../../docs/qa/independent-ac60bd6/evidence.json)
