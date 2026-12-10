# 独立再監査の再現

対象は NSAD-Control 21d255128f09c984682220326bda416af3e1e92d。基準はa102b11e05c1d615e3d07041467a7640fc89b54d。修正PRの製品ファイルと固定NSAD wheelから起動する。セットアップは製品READMEどおりPython 3.13.18、Node 22.24.0を用いる。

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
(cd backend && ../.venv/bin/python -m pytest -o addopts='' -q -p no:cacheprovider)
(cd frontend && npm test && npm run build)
```

[前回監査の手順](https://github.com/miosync-masa/NSAD-Control/blob/e22db740e05552984e2a27495a408e388122c0ae/audit/reaudit/README.md)に従い、PR #2のoracle.pyはd271efcから、PR #4のmatrix.py・operations.py・browser.cjsはe22db74から取得して無変更で使用する。マトリクスの比較元をa102b11とし、候補に21d2551を指定する。両エンジンで実経路が要求と等しいことを確認する。

追加ハーネスは一時保存領域内で正規の合成シナリオを用いる。本番保存先や既存鍵は使用しない。比較するケースは次行110と3の同じ保存位置、NSADペイロードの宣言、検証項目の型、6種類の旧リビジョン操作、初回の鍵作成中断。中断は監査用子プロセスに対して行う。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
NSAD_GATE1_PATH=Standard .venv/bin/python audit/recheck/closure.py \
  Standard /tmp/control-recheck-closure-standard.json
NSAD_GATE1_PATH=Optimized .venv/bin/python audit/recheck/closure.py \
  Optimized /tmp/control-recheck-closure-optimized.json
```

正常終了は証拠採取完了を示す。受入は [報告書](../../docs/qa/independent-recheck/report.md) と [JSON結果](../../docs/qa/independent-recheck/evidence.json) の判定を参照する。
