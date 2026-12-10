# PR #8（556b346）の差分再受入を再実行する

対象は `556b3469a99cdfded239f9fb8316477153816364`。監査 #10 の対象 `fcccdb22c8ea959ad442d290da02fc57f86ff915` をソース差分の起点とする。使用環境は AMD EPYC 9V74、Python 3.13.18、Node 22.24.0、Chromium 156。独立プロセスの起動ヘルパーは [PR #2 の operations.py](https://github.com/miosync-masa/NSAD-Control/blob/d271efc0d139476f11804276313680c859fc0e6b/audit/mvp/operations.py)（`PR2` を同コミットの作業ツリーに設定）。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export QA_CHROMIUM=/usr/bin/chromium
export QA_PUPPETEER=/absolute/path/to/node_modules/puppeteer
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH=$route
  .venv/bin/python audit/pr8-556b346/probe.py "$PR2/audit/mvp/operations.py" \
    "$route" "$out/$route.json"
  .venv/bin/pytest -q backend/tests/test_state_machine_properties.py backend/tests/test_sync_and_access.py \
    -k 'revision or scripted_checkpoint_created_mid_backward_seek'
done
.venv/bin/python audit/pr8-556b346/verify_scope.py
```

ハーネスは一時保存領域を作り、製品で手動保存と台本保存を生成する。保存時と健全な復元時にCORE・Phase 2双方の実経路を照合する。欠損状態へ切り替えたケースは、新規セッションを作らずに停止することを確認する。

異常系では欠損、未来の更新時刻を伴う連続欠損、破損、検出可能な巻き戻り、発番ファイル欠損と封印鍵破損の組み合わせを試す。後者では初回の異常起動前に、監査用の鍵の長さを16バイトにしてから比較用のスナップショットを採る。起動後のファイルをSHA-256・サイズ・モード・更新時刻で照合し、内容や鍵値は出力しない。Chromiumで停止理由、無効なボタン、クリック時のPOST件数を記録し、PNGを出力する。終了コード0は証拠採取の完了を示す。

[監査報告](../../docs/qa/independent-556b346-reaccept/report.md) · [機械可読記録](../../docs/qa/independent-556b346-reaccept/evidence.json)
