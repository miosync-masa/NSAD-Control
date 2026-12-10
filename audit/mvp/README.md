# 独立ハーネスの再現手順

NSAD-Control の監査基準は a102b11e05c1d615e3d07041467a7640fc89b54d。独立コードは監査PRに含まれる。製品ファイルが基準と同一であることを確認してから、NSAD-Controlルートで実行する。Python 3.13.18／Node 22.24.0を使用した。結果の読み方と判定は [監査報告](../../docs/audit/mvp-independent-qa.md) を参照。

## セットアップと配布同一性

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
.venv/bin/python -m pip check
(cd backend && ../.venv/bin/ruff check .)
(cd frontend && npm run build)

export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
(cd backend && NSAD_GATE1_PATH=Standard ../.venv/bin/python -m pytest -p no:cacheprovider)
(cd backend && NSAD_GATE1_PATH=Optimized ../.venv/bin/python -m pytest -p no:cacheprovider)

audit/mvp/wheel_audit.sh /path/to/NSAD
audit/mvp/isolated_bind.sh
```

wheelハーネスは承認済みコミットを持つNSADチェックアウトを読取で使う。Dockerのイメージが取得可能であることを確認する。実行時は依存の取得を先に済ませ、隔離コンテナ内の通信を無効にする。Optimizedの検証には実適格ホストが必要。オラクルと状態ハーネスはフォールバック時に要求経路との相違を失敗として扱う。

## API観測の独立オラクル

ポートが空いていることを確認し、各経路専用の空の保存領域へ起動する。

```bash
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
NSAD_CONTROL_STORAGE=/tmp/control-oracle-standard NSAD_GATE1_PATH=Standard \
  .venv/bin/python -m nsad_control --port 8765
```

別端末で実行する。Optimizedは環境変数と位置引数をOptimizedに合わせ、保存領域・ポートを分ける。

```bash
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
NSAD_GATE1_PATH=Standard .venv/bin/python audit/mvp/oracle.py \
  http://127.0.0.1:8765 Standard /tmp/control-oracle-standard.json
```

## 状態・運用ハーネス

ハーネスが使い捨ての保存領域と空きポートを割り当て、起動、SIGKILL、別PID復元を実験する。

```bash
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
.venv/bin/python audit/mvp/operations.py /tmp/control-operations-standard.json
.venv/bin/python audit/mvp/operations.py --route Optimized /tmp/control-operations-optimized.json
```

ランタイムの由来の負の対照は、別途READMEで構築した**使い捨てvenv**のPythonで実行する。インストール記録を一時的に変え、検査が終わったら復元する。

```bash
/path/to/disposable/.venv/bin/python audit/mvp/provenance_runtime.py \
  --disposable-install /tmp/control-provenance-runtime.json
```

## 実ブラウザ

製品サーバーを、状態が空の監査専用の保存領域で手動起動する。ブラウザハーネスはサーバーを途中で再起動する。Puppeteer 25.19.0は監査用ディレクトリへ導入し、製品のロックファイルを編集しない。Chromiumの実行ファイルはQA_CHROMIUMで指定できる。

```bash
PUPPETEER_SKIP_DOWNLOAD=true npm install --prefix /tmp/control-browser-tools puppeteer@25.19.0
QA_CHROMIUM=/usr/bin/chromium QA_PUPPETEER=/tmp/control-browser-tools/node_modules/puppeteer \
  QA_ROUTE=Standard node audit/mvp/browser.cjs http://127.0.0.1:8765 /tmp/control-browser-standard
```

監査ではローカルの合成デモだけを実行するCloud制約下でChromiumを起動した。出力先にbrowser.jsonと画像を書き出す。長ラベルの試験は独立ページにWSのシナリオ見出しだけを差し替えるテスト入力を与え、観測値は実デモのままとした。
