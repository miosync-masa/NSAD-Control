# PR #3（0fa389f）の独立再監査を再実行する

監査対象は NSAD-Control `0fa389fc07fa4aa858161820ae7c19b6cc06b931`、前回の指摘を再現する対象は `21d255128f09c984682220326bda416af3e1e92d`。数値非回帰の基準は `a102b11e05c1d615e3d07041467a7640fc89b54d`。製品READMEに従い、候補・旧版・基準を個別の作業ツリーと仮想環境にセットアップする。Python 3.13.18、Node 22.24.0を使用した。

| 変数 | 作業ツリー |
|---|---|
| `PR2` | PR #2 の `d271efc0d139476f11804276313680c859fc0e6b`。公開APIから直接NSADを呼ぶオラクルと子プロセス起動ヘルパー。製品は基準と同じ。 |
| `PR4` | PR #4 の `e22db740e05552984e2a27495a408e388122c0ae`。数値・操作・ブラウザの独立ハーネス。 |
| `PR5` | PR #5 の `471c8c64445f0850371a901b51e4f9966a763ada`。前回指摘の `closure.py`。 |
| `PREVIOUS` | `21d255128f09c984682220326bda416af3e1e92d` の製品作業ツリー。 |
| `OUT` | 使い捨ての出力ディレクトリ（`mktemp -d` の絶対パス）。 |

候補のルートで実行する。以下の `route` を `Standard`、`Optimized` に変えて両方実行する。実Optimized用環境は製品ゲートの適格条件を満たす必要があり、経路の受入はCORE・Phase 2の実選択を照合して判定する。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
route=Standard
export NSAD_GATE1_PATH=$route
(cd backend && ../.venv/bin/python -m pytest -o addopts='' -q -p no:cacheprovider)
(cd frontend && npm test && npm run build)
.venv/bin/python -m pip check
sha256sum vendor/nsad/*.whl
```

## 前回指摘と追加の中断試験

旧ハーネスで旧版を実行し、証拠の行3と初回鍵作成の結果を確認する。修正候補用の4行の差分は、鍵が生成される瞬間を捕捉する条件と、最終鍵が存在しない場合の観測値のみを変更する。混在を作る工程や、HTTP・状態同一性の測定は共通である。候補で無変更の旧ハーネスを使うと、以前の「最終パスに空の鍵がある」という停止点には到達しない。

```bash
"$PREVIOUS/.venv/bin/python" "$PR5/audit/recheck/closure.py" "$route" "$OUT/before-$route.json"
cp "$PR5/audit/recheck/closure.py" "$OUT/closure.py"
patch "$OUT/closure.py" < docs/qa/qa2/recheck/closure-compat.diff
.venv/bin/python "$OUT/closure.py" "$route" "$OUT/after-$route.json"
.venv/bin/python "$PR4/audit/reaudit/operations.py" --route "$route" \
  "$PR2/audit/mvp" "$OUT/operations-$route.json"
.venv/bin/python audit/replay-recheck/probe.py "$PR2/audit/mvp/operations.py" \
  "$route" "$OUT/probe-$route.json"
.venv/bin/python scripts/qa2_replay_scan.py 61 "$OUT/scan-$route.json"
```

`probe.py` は使い捨ての保存領域にだけ書き込む。完成した一時鍵を最終名に公開するハードリンクの前後で子プロセスをSIGKILLする。また、自動保存先にディレクトリを作れないエラーを起こし、制御ログ、状態・レコードの位置、障害解消後の保存復元を検査する。7シナリオそれぞれを終端処理の直前で保存し、プロセスを入れ替え、PYTHONHASHSEEDを11から29に変え、保存位置までの観測と終端処理後の観測が一致することを検査する。壁時計の記録と処理遅延の2項目だけを比較から外す。再生速度の指定値0は最速の意味である。

復元時刻を測るときは他の試験を止めて `probe.py` に `--latest-only` を付ける。総合デモの最新保存点からの最初のHTTP復元と、同一プロセスで行3・行1800を交互に3回ずつ復元した時間を得る。子プロセスの起動は計測しない。

## 追加所見：後方シーク直後の保存

HTTP APIで、行250へ直接進めた保存、行310から行250へ戻った直後の保存、戻った後で行311まで進めた保存を作り、各々の保存・一覧・復元を照合する。一時保存領域はケース実行時に新規に作成する。候補、`PREVIOUS`、`PR2` の各venvを用い、Standardと実Optimizedの両方で実行する。

```bash
.venv/bin/python audit/replay-recheck/probe_rewind.py "$route" "$OUT/rewind-$route.json"
```

この再現コードは200と400の実測を記録する。合否は行310から後方シークした保存を、正規の保存として継続使用できるかで判断する。

## 数値とChromium

基準と候補を別ポート・別の一時保存領域で起動する。両サーバーとハーネスに同じ `NSAD_GATE1_PATH` とスレッド環境を設定する。下の例では基準8891と候補8893を使用する。ChromiumとPuppeteerを用意し、`QA_CHROMIUM` と `QA_PUPPETEER` に実行ファイルとモジュールのパスを指定する。

```bash
.venv/bin/python "$PR4/audit/reaudit/matrix.py" "$PR2/audit/mvp/oracle.py" \
  http://127.0.0.1:8891 http://127.0.0.1:8893 "$route" "$OUT/matrix-$route.json"
node "$PR4/audit/reaudit/browser.cjs" http://127.0.0.1:8893 \
  "$OUT/matrix-$route.json" "$OUT/browser-$route"
```

監査条件と保存した結果は [監査報告](../../docs/qa/independent-replay-recheck/report.md) と [機械可読記録](../../docs/qa/independent-replay-recheck/evidence.json) を参照する。
