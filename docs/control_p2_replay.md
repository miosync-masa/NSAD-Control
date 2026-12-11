# 記録した単一設備の再生

ローカル専用のControl-P1.1に、読取専用の入力カタログを追加する。従来の合成7シナリオは設定なしで利用できる。配備前に [事前選択と設計](control_p2_design.md) を確認する。

## 取得と展開

Alibabaの研究・学習目的の記録を使う。圧縮原本、切り出したCSV、学習済み参照、観測ログは運用者管理のローカル領域に置く。全表は圧縮約48 GB・展開約280 GB。C5を使う場合に必要な圧縮3表は合計23,109,488,664バイト。これに設備抽出CSV、モデル、各実行の保存およびログの空きが必要。スクリプトは全表を展開せずメンバーを順に読む。SHA-256と正確な各サイズは [取得スクリプトのARCHIVES](../scripts/alibaba_v2018.py) に固定した。

```sh
scripts/setup.sh
export NSAD_CONTROL_REPLAY_CATALOG=/data/control-catalog
mkdir -p "$NSAD_CONTROL_REPLAY_CATALOG" /data/alibaba/2018 /data/alibaba/cuts
# 下記のコマンドはリポジトリ直下で実行する
```

```sh
archives=/data/alibaba/2018
cuts=/data/alibaba/cuts
.venv/bin/python scripts/alibaba_v2018.py "$archives" fetch machine_usage batch_task batch_instance
.venv/bin/python scripts/alibaba_v2018.py "$archives" verify machine_usage batch_task batch_instance
.venv/bin/python scripts/alibaba_v2018.py "$archives" extract --c5 --window-specs "$cuts/windows" m_384 "$cuts/m_384.csv" > "$cuts/m_384.json"
.venv/bin/python -m nsad_control.replay prepare "$cuts/m_384.json" "$cuts/m_384.csv" "$NSAD_CONTROL_REPLAY_CATALOG"
.venv/bin/python -m nsad_control
```

既に検証対象の原本がある場合はverifyから実行する。Core単独ならmachine_usageだけを取得し、extractの `--c5 --window-specs ...` を省く。Coreの配備IDは `replay-m_384-core-longest`、C5付きは `replay-m_384-longest` となる。抽出先は新規パスを指定する。端末にエラーが出た場合は終了コードと空の標準出力先を確認する。データのない環境で設備名だけを合わせた合成データを配布しない。

原本の転送容量を抑える場合、取得端末で `batch_instance.tar.gz` の SHA-256 を `scripts/alibaba_v2018.py` の固定値と照合する。以下は Bash での設備抽出手順。元行番号を保持し、完走したファイルのみ転送する。

```bash
set -o pipefail
tar -xzOf batch_instance.tar.gz |
  LC_ALL=C awk -F, '$8=="m_384" {print NR "," $0; n++} END {if (!n) exit 1}' |
  gzip -c > m_384_batch_instance.csv.gz.part &&
  mv m_384_batch_instance.csv.gz.part m_384_batch_instance.csv.gz
```

クラウド側で元の2表を verify し、タグ付き extract に `--instance-cut /path/to/m_384_batch_instance.csv.gz` を加える。manifest はクラウドで測った設備抽出の SHA-256 とサイズ、元アーカイブの期待値を別々に記録する。抽出の完全性と元アーカイブの照合は取得端末に依存する。

Core 単独の全行照合には、独立に抽出した行番号付き原表と、同じ評価区間の CLI 出力を使う。独立スクリプトは正常参照を固定 wheel から再構築し、参照の指紋、各行、終端、実行経路を照合する。

```bash
set -o pipefail
tar -xzOf "$archives/machine_usage.tar.gz" |
  LC_ALL=C awk -F, '$1=="m_384" {print NR "," $0; n++} END {if (!n) exit 1}' > "$cuts/independent-raw.csv"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route"
  .venv/bin/python -m nsad_control.replay core replay-m_384-core-longest > "$cuts/core-$route.jsonl" || exit 1
  .venv/bin/python scripts/verify_alibaba_core.py "$cuts/independent-raw.csv" \
    "$NSAD_CONTROL_REPLAY_CATALOG/replay-m_384-core-longest" "$cuts/core-$route.jsonl" "$route" --policy LONGEST_CONTIGUOUS || exit 1
done
```


## 汎用入力と配備同一性

UTF-8のCSVヘッダーは `source_id,timestamp,<特徴量を指定順に>,tag,tag_available_at`。指令のない入力は末尾2列を省く。時刻・周期は秒、IDは設備内で一意な不透明文字列。重複ID・時刻、逆順、列違い、非有限の数値リテラルは取り込み拒否。欠損は空欄。圧縮元表を時刻順に整列するときも元の表行番号を保持する。任意の `quality_column: true` では特徴量直後に `quality` 列を追加する。欠損セルの理由を特徴名から `source_missing` または `out_of_range` へのJSONオブジェクトで表す。公開wheelのカウンタリセットマスク、途絶イベント、観測不能状態は各行に残る。

以下はマニフェストの記入例。CSVの実測ハッシュと設備固有の値を指定する。

```json
{
  "schema": "local-replay-v1",
  "id": "replay-pump",
  "dataset": "commissioning-run", "version": "1", "origin": "local data logger",
  "equipment_id": "pump-01", "stream_id": "pump-01/logger-a",
  "time_origin": "seconds since recording start",
  "csv_sha256": "<CSVのSHA-256>",
  "sampling_interval": 10, "rate_time_unit": 10,
  "reference": [0,259200], "evaluation": [345600,691200],
  "features": [
    {"name":"pressure","kind":"instantaneous","unit":"kPa","engine_unit":"kPa"},
    {"name":"flow_total","kind":"counter","unit":"L","engine_unit":"L/10s"}
  ],
  "tag_source": null
}
```

タグを利用する場合は `tag_source` に取得元・導出規則を指定し、各行の利用可能時刻が採取時刻以下であることを要求する。局所的なシミュレータのCSVには `"data_origin":"synthetic"` を指定する。研究のC5は計画負荷由来で、設備から取得した指令のラベルとは区別される。汎用入力で `reference_policy` を省略した場合は `FIRST_CONTIGUOUS`。Alibaba変換器は `LONGEST_CONTIGUOUS` を指定する。指定参照期間内で有効行数が最大の連続区間を選び、同長なら採取時刻が最も早い区間を使う。実使用範囲とタグ別件数をmanifestに保存する。wheelの既定適合設定（Core K=1・条件付きM2）を適用する。支持不足が判明したときはその結果を記録する。

prepareは入力CSVのコピー、静的参照、特徴順・単位・変換・区間・モデルハッシュ・wheelを含むmanifestを同期する。カタログFDに排他を取って新規IDへ改名し親を同期した後、manifestのダイジェストを含むREADYを公開する。中断時にREADYがなければ未配備。同じ入力を再指定すると確定済みの完全なソースとモデルを検証し、受領記録を作成できる。既存IDへ異なる入力を上書きする運用は認めない。カタログのファイルおよび参照pickleは信頼済みローカル管理者だけが書き込む。オンラインAPIからモデル・ファイルパスを指定する機能はない。開始・復元時に入力と静的参照を再ハッシュし、実行中は処理バッチの開始時にメンバーの同一性を検査する。セッションは検証済みの入力をメモリに保持する。コピー元CSVをアーカイブした後も配備済みコピーから再生できる。

## 操作と照合

タグ付き配備をシナリオ選択欄から設備名で選ぶ。Aの原記録ID・採取秒・前処理前後値、Dの指令、Gの配備指紋を確認する。LIVEは再生ヘッドを追尾する表示。ローカルのリアルタイム設備通信は行わない。R1/R2/R4は同じ評価行の異なる観測。R3では windows に生成された観測・置換の両specを同じCSVから個別にprepareし、それぞれを選択する。置換が適用された行には元タグと置換フラグを保存する。対象窓が0件の場合もselection.jsonに残す。R5は評価中央で手動保存し、バックエンド再起動後にGから復元する。R6は評価全体の再生。エクスポートは /api/export/records.jsonl と /api/export/events.jsonl。タグなし入力には次のCore単独経路を使用する。

```sh
.venv/bin/python -m nsad_control.replay core replay-pump > /data/control-output/pump.jsonl
```

専用のローカルサーバーで、両経路をそれぞれ起動して検証する。環境変数NSAD_GATE1_PATHは起動前に設定し、OptimizedはGの実経路を確認する。各測定先には新規ディレクトリを指定する。

```sh
.venv/bin/python scripts/measure_replay.py http://127.0.0.1:8765 replay-m_384-longest /data/control-output/run1 --restart
git fetch origin refs/pull/2/head
git show FETCH_HEAD:audit/mvp/oracle.py > /tmp/nsad-control-audit-oracle.py
.venv/bin/python scripts/replay_oracle.py "$NSAD_CONTROL_REPLAY_CATALOG/replay-m_384-longest" /data/control-output/run1/records.jsonl /tmp/nsad-control-audit-oracle.py Standard
.venv/bin/python scripts/compare_tag_pair.py replay-m_384-longest-r3-high-0-observed replay-m_384-longest-r3-high-0-counterfactual
node scripts/replay_browser.cjs http://127.0.0.1:8765 replay-m_384-longest /data/control-output/browser1
```

Oracleは監査#2の投影コードをハッシュ検証し、配備のCSV・静的モデルを独自に読み、公開wheelを直接呼ぶ。比較には同一の実行経路、単行境界、順序を要求する。ブラウザ計測はQA用PuppeteerとChromiumを使う（QA_PUPPETEERとQA_CHROMIUMで既存のインストール先を指定できる）。ソース行の欠落、エラー、表示幅、heap・layout・script時間の前後、記録再生の表示を調べる。計測・画像にはローカルデータが含まれる。


### m_384 の研究時C5との照合

`check_alibaba_c5.py` は計画CPUを別途結合し、研究アダプターから全時刻のC5と distinct 窓を再計算する。引数は順に batch_task 原本、元行番号付きbatch_instance設備抽出、元行番号付きmachine_usage設備抽出、タグ付き変換CSV、NSAD研究ソース（338cf6e）、抽出が生成した selection.json。成立した全窓について prepare 後に `compare_tag_pair.py` を両経路で実行する。全行エクスポートに対するタグ別・状態別の集計は `scripts/summarize_tagged_replay.py records.jsonl manifest.json` で再計算できる。
