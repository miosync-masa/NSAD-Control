# Control-P1 D-33 独立受入監査の再実行

監査対象は PR #18 `09fef8e73514dc31617866f88a9310789d600e41`、差分基準は PR #14 `aae0491fd3c5b23b7b3a3d856ed59a705be05d7d`。結果は [監査報告](../../docs/qa/independent-control-p1-d33/report.md) と [機械可読記録](../../docs/qa/independent-control-p1-d33/evidence.json) を参照する。

ここにあるコードは監査用で、製品コードは import しない。例外は二つある。`crash_model_audit.py` は、開発者の `VolatileStorageCrashModel` を無変更で読み込む。`route_check.py` は `create_app` を使う。どのプローブも、バックエンドを `faultsrv.py` 経由の別 OS プロセスとして起動する。`faultsrv.py` は、`os.fsync`／`os.replace`／`os.rename`／`Runner.save_checkpoint` の戻りに、EIO・ENOSPC・停止を注入する。注入規則は `CTL/rules.json` から呼び出しごとに読み直す。

## 準備

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NSAD_GATE1_PATH=Standard
cd audit/control-p1-d33
PY=../../.venv/bin/python
out=$(mktemp -d)
```

差分基準で再現するときは、`aae0491` のワークツリーを `PYTHONPATH=$BASE/backend` として渡す。

## D-33 の独立プローブ

```bash
$PY probe_r01.py "$out/w-r01" "$out/r01-Standard.json"
$PY probe_r02.py "$out/w-r02" "$out/r02-Standard.json"
$PY probe_r03.py "$out/w-r03" "$out/r03-Standard.json"
$PY probe_view.py "$out/w-view" "$out/view-Standard.json"
$PY probe_rootmove.py "$out/w-root" "$out/rootmove-Standard.json"
```

各プローブの内容は次のとおり。

| プローブ | 内容 | 期待結果 |
|---|---|---|
| `probe_r01.py` | 実体の親の `fsync` EIO と、別名・EIO継続・EIO解除の3段起動。別名の付替え（待機中・再生中・長いシーク中）。 | 4/4 |
| `probe_r02.py` | 公開の10境界。各境界で競合者・ロック保持下の読取者・次の所有者を当てる。 | 10/10 |
| `probe_r03.py` | 実体パス・同じ親の別名・別の親の別名で、手動・台本・自動基点の意味論を比べる。 | 同一 |
| `probe_view.py` | ビューまたは台帳の停止中の削除（合否あり）。実行中のビュー削除（観察）。 | V1・V2 合格 |
| `probe_rootmove.py` | 保存領域の根の改名（待機中・再生中・長いシーク中・台本保存をまたぐシーク中）。 | 監査時点の PR #18 と `aae0491` は seek 系2件が不合格（D33-A01） |

## D33-A01 修正の再確認（`d609614`）

```bash
$PY probe_rootmove.py "$out/w-root" "$out/rootmove-Standard.json"
$PY probe_rootmove_sweep.py "$out/w-sweep" "$out/rootmove-sweep-Standard.json"
$PY probe_rootmove_inflight.py "$out/w-inflight" "$out/rootmove-inflight-Standard.json"
```

| プローブ | 内容 |
|---|---|
| `probe_rootmove.py` | 修正前と同じ無変更の4モード。 |
| `probe_rootmove_sweep.py` | 長いシークと、台本保存をまたぐシークで、移動の時点を変えて試す（移動のみ、または移動直後に空ディレクトリで置換）。合否は厳密で、移動後はどこへの書込みも認めない。 |
| `probe_rootmove_inflight.py` | エンジンのシリアライザが `core.ckpt` を置換する直前で停止させ、その間に移動する。移動後の書込みがドット名のステージング内に限られること、未公開であること、次の所有者がステージングを除去することを確かめる。 |

## 電源断モデル

```bash
$PY crash_model_audit.py ../.. "$out/w-crash" "$out/crashmodel-Standard.json"
```

開発者の2種類の像に加えて、次の像を作る。

- writeback（未同期データが装置まで届いた状態）
- torn（未同期データの半書き）
- ディレクトリ単位の部分永続化

確定点には、シーク応答で返したリビジョンを加える。重複除去が異なる状態を併合していないかを、モードを含む厳格キーで確かめる。

## 実ext4（root権限、使い捨てイメージ）

```bash
truncate -s 512M /tmp/e4.img && mkfs.ext4 -q -F -m 0 /tmp/e4.img
mkdir -p /tmp/e4 && mount -o loop /tmp/e4.img /tmp/e4
$PY probe_ext4.py /tmp/e4 "$out/ext4-Standard.json"
$PY probe_ext4_scripted.py /tmp/e4 "$out/ext4-scripted-Standard.json"
for p in r01 r02 r03; do $PY probe_$p.py /tmp/e4/$p "$out/ext4-$p-Standard.json"; done
umount /tmp/e4
```

各プローブの内容は次のとおり。

- `probe_ext4.py`：障害注入なしの実ENOSPCを、残量0〜1 MiBの5段階で起こす。あわせて、別プロセスの排他とSIGKILL後の引継ぎを調べる。
- `probe_ext4_scripted.py`：ENOSPC中に台本保存をまたぐシークをして、失敗がどう記録されるかを確かめる。

96 MiBのイメージでは、R01〜R03の連続実行中に容量が尽きる。

## 停止画面（STORAGE_LOCKED）

```bash
QA_CHROMIUM=/path/to/chromium QA_PUPPETEER=/path/to/node_modules/puppeteer \
  $PY probe_locked_ui.py "$PR11/audit/pr8-556b346/stop.cjs" "$out/w-locked" "$out/locked-ui-Standard.json"
```

PR #11 の `stop.cjs` を無変更で、ロック保持中の競合サーバーに使う。

## 既存ハーネス（無変更で再実行）

| ハーネス | 期待結果 |
|---|---|
| PR #15〜#17 の固定プローブ | 9/9 |
| `scripts/cp1_fault_injection_harness.py` | 15/15、310／620／23／15／3、tmpfs ENOSPC 503 |
| `scripts/cp1_concurrency_harness.py` | 7/7 |
| `scripts/qa2_state_machine_scan.py` | 130遷移 |
| `audit/final-mvp/concurrent_publication.py` と `stop_browser.py` | 合格 |
| PR #11 `probe.py`、PR #12 `startup_order.py` | 合格 |
| PR #4 `matrix.py` と PR #2 `oracle.py` の数値比較 | 7シナリオ・92,445比較 |
| PR #4 `browser.cjs`（Chromium） | 7/7シナリオ |

root で Chromium を動かすときは、`browser.cjs` 自身が用意している `QA_NO_SANDBOX=1` を使う。ハーネスは変更しない。

数値オラクルの基準サーバーは、PR #2 `d271efc` のチェックアウトで起動する。製品バイトは `a102b11` と同一である。依存は候補の venv を使い、`PYTHONPATH` で基準のバックエンドを指す。

## 記録の生成

```bash
$PY summarize.py ../../docs/qa/independent-control-p1-d33/raw ../../docs/qa/independent-control-p1-d33/evidence.json
```

実Optimizedは、適格CPU（AMD EPYC 9V74）でのみ実行する。フォールバックは合格にならない。本監査の環境は非適格のため、未実行である。
