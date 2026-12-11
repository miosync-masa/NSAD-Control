# Control-P2（PR #22 `d758fc5`）独立受入監査の再実行手順

監査対象はドラフト [PR #22](https://github.com/miosync-masa/NSAD-Control/pull/22) ブランチ `feat/control-p2-operational-replay` HEAD `d758fc52aa07e136dc3edb52fc7281e8ea87be77`、差分基準は Control-P1.1 承認後の `main` `360c90e392100b2cf5ddd21eaf13005c3aed9304` である。独立受入監査の総合報告は [`docs/qa/independent-control-p2/report.md`](../../docs/qa/independent-control-p2/report.md)、機械可読集計は [`docs/qa/independent-control-p2/evidence.json`](../../docs/qa/independent-control-p2/evidence.json)、各プローブの生出力は [`docs/qa/independent-control-p2/raw/`](../../docs/qa/independent-control-p2/raw/)、実 Chromium 画面証跡は [`docs/qa/independent-control-p2/screenshots/`](../../docs/qa/independent-control-p2/screenshots/) を参照する。

## 独立監査スイートの構成と独立性境界

| ファイル | 監査項目 | 製品コード `nsad_control` の import | 役割 |
|---|---|---|---|
| [`scan_parent_batch_instance.c`](scan_parent_batch_instance.c) / [`fetch_and_scan_parent.py`](fetch_and_scan_parent.py) | `QA-A1` | **なし（C99 独立スキャナ）** | Alibaba v2018 公式親原本 `batch_instance.tar.gz`（21.2 GB）の SHA-256 検証、全 `1,351,255,775` 行のストリーム走査、`m_384` 全 `352,562` 行（1 始まりの元 CSV 行番号付き）抽出、Stage 0 原本抽出とのバイト一致検証 |
| [`independent_alibaba_audit.py`](independent_alibaba_audit.py) | `QA-A2..A3` / `QA-B1..B4` / `QA-C1..C3` / 直接 wheel `QA-D`・`QA-E` | **なし（固定 wheel 公開 API のみ）** | `machine_usage.tar.gz`・`batch_task.tar.gz`・番号付き `m_384` 抽出から `Raw-5D`／`Rate-5D`・34 連続参照区間・`FIRST_CONTIGUOUS`／`LONGEST_CONTIGUOUS`・因果 `C5` タグ（未来イベント削除・改変の非漏洩試験を含む）・P1b 反事実タグ置換 6 窓を独立再構成し、固定 wheel を直接駆動 |
| [`independent_wheel_oracle.py`](independent_wheel_oracle.py) | `QA-D1` / `QA-D2` / `QA-F3` | **なし（固定 wheel 公開 API のみ）** | Control の CLI 出力（`core`）および HTTP エクスポート（`records.jsonl`, `events.jsonl`, `/api/snapshot`）を、固定 wheel の `CausalRateTransformer`・`NSADStreamingEngine`・`ContextConditionedNSADEngine` 直接実行結果と全 `248,832` 複合項目で突合。連続完走と中央 `17,166` 行別プロセス復元の全 `34,334` 記録一致も検証 |
| [`probe_p2_http_and_perf.py`](probe_p2_http_and_perf.py) | `QA-F3` / `QA-H` | **なし（別 OS プロセス HTTP / WebSocket）** | 実 `ext4` 上でバックエンドを独立 OS プロセスとして起動し、`1x` 再生・一時停止、前方／後方シーク、旧リビジョン 6 操作＋跨ぎ復元の HTTP 409 拒否、中央 `17,166` 行保存、参照欠損時の復元拒否（HTTP 400）、別プロセス（新 `boot_id`）からの全行再演算照合付き復元と完走、処理遅延・MAX 速度・RSS 推移・WebSocket 再同期量を測定 |
| [`probe_p2_adversarial.py`](probe_p2_adversarial.py) | `QA-F1` / `QA-F2` / `QA-F4` | `nsad_control.replay` / HTTP `TestClient` | 配備同一性の拒否系 10 ケース（`unpickle` 前の SHA-256／`READY` 検証による信頼不能 `.ref` pickle 爆弾遮断を含む）と、実 `ext4` および Linux mount namespace 上の実カーネル `tmpfs` `ENOSPC`（`unshare -Ur -m`）を含む配備作成トランザクション障害 9 ケースを検証 |
| [`probe_p2_browser.cjs`](probe_p2_browser.cjs) | `QA-G` / ブラウザ `QA-H` | **なし（実 Chromium + CDP WebSocket）** | Headless Chromium で `replay-m_384-longest` 全 `34,334` 行を MAX 完走し、5 特徴量と Gate 1 六観測器の分離、Phase 2 `HOLD` の `INSPECT` 表示、三つの時計モーダル、UI シーク・保存・模擬途絶・`バックエンド再起動`（`os.execv` 後の WS 自動再接続）・UI 復元、反事実タグバッジ、`1920`／`1280` 幅レイアウト、JS ヒープ・DOM ノード数を検証 |
| [`summarize.py`](summarize.py) | 全項目集計 | **なし** | `docs/qa/independent-control-p2/raw/*.json` から [`docs/qa/independent-control-p2/evidence.json`](../../docs/qa/independent-control-p2/evidence.json) を生成 |

---

## 1. 環境準備（実 `ext4` 作業領域）

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
npm --prefix frontend run build
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NSAD_GATE1_PATH=Standard
PY=.venv/bin/python
WORK=$(mktemp -d /var/lib/disk-mounts/audit-p2-XXXXXX)
RAW=docs/qa/independent-control-p2/raw
SHOTS=docs/qa/independent-control-p2/screenshots
mkdir -p "$WORK/catalog" "$WORK/tmp" "$RAW" "$SHOTS"
export TMPDIR="$WORK/tmp"
```

---

## 2. `QA-A`〜`QA-E`：Alibaba v2018 親原本走査と独立再構成

`ALIBABA_DIR` に公式配布の `machine_usage.tar.gz`・`batch_task.tar.gz`・`machine_meta.tar.gz`・`container_meta.tar.gz` を配置する。親 `batch_instance.tar.gz` を再取得して全 `1,351,255,775` 行から検証する場合は以下を実行する。

```bash
# QA-A1: 親 batch_instance.tar.gz の SHA-256 検証と全 13.5 億行スキャン
$PY audit/control-p2/fetch_and_scan_parent.py fetch \
  --dest "$WORK/batch_instance.tar.gz" --sha-out "$WORK/batch_instance.sha256"
$PY audit/control-p2/fetch_and_scan_parent.py verify-and-scan \
  --archive "$WORK/batch_instance.tar.gz" \
  --precomputed-sha-file "$WORK/batch_instance.sha256" \
  --cut-gz-out "$WORK/m_384_batch_instance.csv.gz" \
  --stage0-cohort /path/to/NSAD/ALIBABA/v2018/cohort_batch_instance.csv \
  --report-out "$RAW/qa_a1_parent_batch_instance.json" \
  --delete-archive-after

# QA-A2..A3, QA-B1..B4, QA-C1..C3, 直接 wheel QA-D / QA-E
$PY audit/control-p2/independent_alibaba_audit.py \
  --alibaba-dir "$ALIBABA_DIR" \
  --numbered-batch-instance "$WORK/m_384_batch_instance.csv.gz" \
  --nsad-repo /path/to/NSAD \
  --export-dir "$WORK/indep_csv" \
  --output "$RAW/qa_abcde_independent_alibaba.json"
```

---

## 3. 実 `ext4` カタログ配備と `QA-D`・`QA-E`・`QA-F`・`QA-G`・`QA-H`

```bash
# Control 変換器での配備生成（独立生成 CSV と SHA-256 完全一致を確認済）
$PY scripts/alibaba_v2018.py extract --machine m_384 --reference-policy LONGEST_CONTIGUOUS \
  "$ALIBABA_DIR" "$WORK/conv_core"
$PY scripts/alibaba_v2018.py extract --with-c5-tags --emit-r3-windows \
  --batch-instance "$WORK/m_384_batch_instance.csv.gz" \
  --machine m_384 --reference-policy LONGEST_CONTIGUOUS \
  "$ALIBABA_DIR" "$WORK/conv_c5"

PYTHONPATH=backend $PY -m nsad_control.replay prepare \
  "$WORK/conv_core/m_384.json" "$WORK/conv_core/m_384.csv" "$WORK/catalog"
PYTHONPATH=backend $PY -m nsad_control.replay prepare \
  "$WORK/conv_c5/m_384.json" "$WORK/conv_c5/m_384.csv" "$WORK/catalog"
for spec in "$WORK/conv_c5/r3/"*.json; do
  PYTHONPATH=backend $PY -m nsad_control.replay prepare \
    "$spec" "$WORK/conv_c5/m_384.csv" "$WORK/catalog"
done

# QA-D1: Core CLI オラクル
NSAD_CONTROL_REPLAY_CATALOG="$WORK/catalog" PYTHONPATH=backend \
  $PY -m nsad_control.replay core replay-m_384-core-longest > "$WORK/core_cli.jsonl"
$PY audit/control-p2/independent_wheel_oracle.py core-cli \
  --deployment-dir "$WORK/catalog/replay-m_384-core-longest" \
  --cli-jsonl "$WORK/core_cli.jsonl" \
  --output "$RAW/qa_d1_core_cli_oracle.json"

# QA-F3 & QA-H: HTTP/WebSocket 実再生・中央 17,166 行保存・別プロセス復元・性能測定
$PY audit/control-p2/probe_p2_http_and_perf.py \
  --catalog "$WORK/catalog" --work-dir "$WORK/http_perf" --phase process1 \
  --output "$RAW/qa_f3_h_http_and_perf.json"
$PY audit/control-p2/probe_p2_http_and_perf.py \
  --catalog "$WORK/catalog" --work-dir "$WORK/http_perf" --phase process2 \
  --output "$RAW/qa_f3_h_http_and_perf.json"

# QA-D2 & QA-F3: 固定 wheel 直接フルフィールドオラクル（248,832 比較＋復元前後 34,334 行比較）
git show d271efc0d139476f11804276313680c859fc0e6b:audit/mvp/oracle.py > "$WORK/oracle.py"
$PY scripts/replay_oracle.py "$WORK/oracle.py" "$WORK/catalog/replay-m_384-longest" \
  "$WORK/http_perf/continuous_export/records.jsonl" Standard "$RAW/qa_d2_pr2_fixed_projection.json"
$PY audit/control-p2/independent_wheel_oracle.py http-export \
  --deployment-dir "$WORK/catalog/replay-m_384-longest" \
  --continuous-dir "$WORK/http_perf/continuous_export" \
  --restored-dir "$WORK/http_perf/restored_export" \
  --pr2-oracle "$WORK/oracle.py" \
  --route Standard \
  --output "$RAW/qa_d2_f3_http_wheel_oracle.json"

# QA-F1, QA-F2, QA-F4: 同一性拒否 10 ケース＋実 ext4 / tmpfs ENOSPC 配備トランザクション 9 ケース
PYTHONPATH=backend $PY audit/control-p2/probe_p2_adversarial.py \
  --work-dir "$WORK/adv" --output "$RAW/qa_f1_f2_f4_adversarial.json"

# QA-G & Browser QA-H: 実 Chromium 34,334 行再生・UI・WebSocket 再接続監査
PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
NSAD_CONTROL_STORAGE="$WORK/browser_storage" NSAD_CONTROL_REPLAY_CATALOG="$WORK/catalog" \
  PYTHONPATH=backend $PY -m nsad_control --host 127.0.0.1 --port "$PORT" &
SRV_PID=$!
QA_CHROMIUM=/path/to/chrome QA_PUPPETEER=/path/to/puppeteer-core QA_NO_SANDBOX=1 \
  node audit/control-p2/probe_p2_browser.cjs "http://127.0.0.1:$PORT" \
  replay-m_384-longest replay-m_384-longest-r3-high-0-counterfactual "$RAW" "$SHOTS"
kill "$SRV_PID" 2>/dev/null || true
```

---

## 4. `QA-I` 非回帰スイートと集計

[`audit/control-p1-1/README.md`](../control-p1-1/README.md) および [`audit/control-p1-d33/README.md`](../control-p1-d33/README.md) の全非回帰ハーネス（バックエンド 161 試験、フロントエンド 7 試験＋本番ビルド、合成 7 シナリオ数値オラクル 92,445 比較、合成 Chromium 7/7、実データカタログ有効下の状態機械 130 遷移、Control-P1 障害注入 15/15、プロセス間排他 7/7、Control-P1.1 初回発番 50/50、PR #15〜#17 固定プローブ 9/9、`R01`〜`R03`、`D33-A01` `4/4`、`D33-A02`／`A03` `I-16`／`I-17`）を実 `ext4` 上で実行し、以下で `evidence.json` を生成する。

```bash
$PY audit/control-p2/summarize.py "$RAW" docs/qa/independent-control-p2/evidence.json
rm -rf "$WORK"
```

実 `Optimized` 経路は適格 CPU（AMD EPYC 9V74）でのみ実行可能である。非適格 CPU 上での `Standard` フォールバックは `Optimized` 合格として計上しない。
