# Codex独立再監査の再実行

修正対象コミットは923b475943016efbaa895a1e26f6701afde3edb5。比較元はa102b11e05c1d615e3d07041467a7640fc89b54dで、PR #2のd271efc0d139476f11804276313680c859fc0e6bから旧ハーネスを取り出す。製品ソースと旧オラクルはそれぞれの固定コミットで使用する。測定範囲と結果は [再監査報告](../../docs/qa/independent-reaudit/report.md)。

## 固定環境

製品のREADMEどおりPython 3.13.18とNode 22.24.0を使い、基準版と修正版を別のワークツリー・venvに導入する。PR #2のハーネスは基準版と製品バイトが同じため、PR #2のチェックアウトを基準サーバーに使える。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
(cd backend && ../.venv/bin/python -m pytest -o addopts='' -q -p no:cacheprovider)
(cd frontend && npm test && npm run build)
.venv/bin/python -m pip check
.venv/bin/python audit/reaudit/sources.py /tmp/control-reaudit-sources.json
audit/reaudit/isolated_bind.sh
```

実Optimizedは適格ホストで、両サーバーとハーネスにNSAD_GATE1_PATH=Optimizedを設定する。経路のフォールバックは合格にならない。テストの途中で製品を変更しない。

## 数値比較

基準サーバーと候補サーバーを各々ループバックに別ポート・別保存領域で起動する。例では基準8841、候補8843をStandardで起動する。次に両サーバーを実Optimizedで起動し直し、経路引数もOptimizedに変える。

```bash
NSAD_GATE1_PATH=Standard .venv/bin/python audit/reaudit/matrix.py \
  /path/to/pr2/audit/mvp/oracle.py http://127.0.0.1:8841 http://127.0.0.1:8843 \
  Standard /tmp/control-reaudit-matrix-standard.json
```

## 復元、コマンド競合、由来

次のハーネスは使い捨ての保存領域でサーバーを起動し、通常の復元・異常保存の拒否・SIGKILLの中断を調べる。別位置／別シナリオからのコピーには合成データで作った正規の保存メンバーを使用する。

```bash
.venv/bin/python audit/reaudit/operations.py /path/to/pr2/audit/mvp /tmp/control-reaudit-operations.json
NSAD_GATE1_PATH=Optimized .venv/bin/python audit/reaudit/operations.py --route Optimized \
  /path/to/pr2/audit/mvp /tmp/control-reaudit-operations-optimized.json
.venv/bin/python audit/reaudit/operations.py --live-only \
  /path/to/pr2/audit/mvp /tmp/control-reaudit-live-refusal.json
```

由来拒否は別途作成した使い捨てのvenvで実行する。PEP 610記録を一時変更して元に戻す。製品ファイルには触れない。

```bash
QA_DISPOSABLE_INSTALL=1 /path/to/disposable/.venv/bin/python audit/reaudit/operations.py \
  --disposable-provenance /path/to/pr2/audit/mvp /tmp/control-reaudit-provenance.json
```

## Chromium

候補サーバーに対して実行する。製品のロックとは独立したPuppeteer 25.19.0を使用した。

```bash
PUPPETEER_SKIP_DOWNLOAD=true npm install --prefix /tmp/control-reaudit-browser-tools puppeteer@25.19.0
QA_CHROMIUM=/usr/bin/chromium QA_PUPPETEER=/tmp/control-reaudit-browser-tools/node_modules/puppeteer \
  node audit/reaudit/browser.cjs http://127.0.0.1:8843 \
  /tmp/control-reaudit-matrix-standard.json /tmp/control-reaudit-browser
```

作業ログ・観測レコード・画面が相互に一致するかを証拠として保存する。操作試験の終了コードは証拠採取の成否を示すため、修正の判定には [機械可読記録](../../docs/qa/independent-reaudit/evidence.json) を用いる。
