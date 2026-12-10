# NSAD-Control MVP 最終差分受入監査を再実行する

監査対象はmain `2f2470f9cd8113cdccaec636a54439d9c13c711f`。PR #8の最終実装 `5a08212afc1ce5b8181960d3a3a4867c8d9eb0ec` と同じツリーである。差分の基準は `ac60bd6521234658aa6968a60076076d1d43ea7f`。並行試験の修正前対照は `1025f99917172386a4e9d57840d7162ab67518f6`。

製品READMEに従う。監査環境はAMD EPYC 9V74、Python 3.13.18、Node 22.24.0、Chromium 156。以下の変数に指定コミットの作業ツリーを設定する。

| 変数 | 参照 |
|---|---|
| `PR2` | PR #2の `d271efc0d139476f11804276313680c859fc0e6b`。独立バックエンド起動ヘルパー。 |
| `PR11` | PR #11の `985c7dacdb162ff1a0296dd0c38cc1822961cee0`。健全時の別プロセス復元および停止画面のハーネス。 |
| `PR12` | PR #12の `fc78272b2ecf40fe726e63b83500fa61114e76c1`。再検査の欠損を再現するハーネス。 |
| `PRE_COPY` | `1025f99917172386a4e9d57840d7162ab67518f6` を独立venvに導入した作業ツリー。 |

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export QA_CHROMIUM=/usr/bin/chromium
export QA_PUPPETEER=/absolute/path/to/node_modules/puppeteer
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH=$route
  .venv/bin/python "$PR12/audit/pr8-ac60bd6/startup_order.py" "$route" "$out/pr12-$route.json"
  .venv/bin/python "$PR11/audit/pr8-556b346/probe.py" "$PR2/audit/mvp/operations.py" \
    "$route" "$out/pr11-$route.json"
  .venv/bin/python audit/final-mvp/stop_browser.py "$PR12/audit/pr8-ac60bd6/startup_order.py" \
    "$PR11/audit/pr8-556b346/stop.cjs" "$route" "$out/stop-$route.json"
  .venv/bin/python audit/final-mvp/concurrent_publication.py "$route" "$out/concurrent-$route.json"
  .venv/bin/python scripts/qa2_state_machine_scan.py "$out/state-$route.json"
  .venv/bin/pytest -o addopts='' -q backend/tests/test_checkpoint_acceptance.py \
    backend/tests/test_state_machine_properties.py backend/tests/test_sync_and_access.py \
    -k 'revision or scripted_checkpoint_created_mid_backward_seek or stop_mode_startup or damaged_key or startup_recheck or stateful_property or status_never_shows or operations_at_finished_end or concurrent_play_seek'
done
probe="$PWD/audit/final-mvp/concurrent_publication.py"
(cd "$PRE_COPY" && NSAD_GATE1_PATH=Standard .venv/bin/python "$probe" Standard "$out/pre-copy.json")
```

修正前対照の並行ハーネスは、公開集計の漏れを記録して終了コード1を返す。対象mainでは成功する。ハーネスは実際の通知イベントが出た直後のワーカーを待機させ、その間にHTTPとWebSocketで観測する。再開後はRESTのレコード列から配信件数、エンジン状態のネストした集計、通知件数を独立に再集計する。

停止ブラウザ試験は、PR #12の保存生成・比較関数と、PR #11のChromium検査を使用する。監査用ファイルの削除を再検査直前に起こし、診断表示と無効化を確認した後のストレージを比較する。元ハーネスは無変更で、別に再実行する。

[監査報告](../../docs/qa/independent-final-mvp/report.md) · [機械可読記録](../../docs/qa/independent-final-mvp/evidence.json)
