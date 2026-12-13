# Control-P3.1 Stage 2 正式閉鎖

**GO**。Carbon の[最終独立監査](../independent-control-p3-1-stage2-f07/report.md)を受け入れた。必須42/42、F01〜F07 全件 CLOSED、新規所見0、監査器自己検証251件。承認は Stage 2 まで。Stage 3 は未着手で、P3.1 全体の承認は別途必要。

## 確定点

|対象|コミット・識別子|
|---|---|
|基準 main|`cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71`|
|[製品 PR #24](https://github.com/miosync-masa/NSAD-Control/pull/24) の監査対象 HEAD|`28d3d31a537633431593d81f0d9868c38f3028fd`|
|製品を main に統合|`fc9ccdfd574f621aefa106939d744fa48ba73d48`|
|全監査証拠の統合完了|`5b67803dd5d685d9603c83feb9e4a3c06ee73a72`|
|閉鎖記録を含む最終 main|注釈タグ `control-p3.1-stage2` の参照先。下記のコマンドで取得|

製品統合時のツリーは監査対象 HEAD と同一。証拠統合時のツリーは最終監査 HEAD `16dd7e048ca4207ae17ee9d2abf6f953e055b2ac` と同一。以後、凍結点までの差分はこの文書と [86ファイルの SHA-256 一覧](stage2-audit.sha256) のみ。最終コミット自身の SHA を本文には埋め込まない。タグの注釈に最終コミット・CI・非回帰結果を記録する。

## 監査の履歴

各監査の親はその回の製品対象。#26 → #27 → #28 → #29 の順に main に統合し、先行監査ファイルの Git オブジェクトとモードが変わらないことを確認した。過去の NO-GO は当時の判定として保持する。各 JSON と同じ階層の raw/ に反例・修正前後比較・再計測前の記録を含めて保全した。各回の保存済み証拠を Standard 指定で再集計し、終了値と出力 JSON のバイト一致を検査した。

|PR・監査HEAD|監査対象|当時の判定・終了値|自己試験|証拠・再現手順|main マージ|
|---|---|---|---:|---|---|
|[#26](https://github.com/miosync-masa/NSAD-Control/pull/26) 8184c51|8f5822c|26/29 NO-GO・1|50|[JSON](../independent-control-p3-1-stage2/evidence.json) · [手順](../../../audit/control-p3-1-stage2/README.md)|367feba7c42500f22f49a1189c612792c6f20e4c|
|[#27](https://github.com/miosync-masa/NSAD-Control/pull/27) a195825|aa53c50|35/36 NO-GO・1|61|[JSON](../independent-control-p3-1-stage2-closure/evidence.json) · [手順](../../../audit/control-p3-1-stage2-closure/README.md)|9608e60379d4b9bdf1bfd109dc93af64de37121b|
|[#28](https://github.com/miosync-masa/NSAD-Control/pull/28) 96b1f8e|dadbbd0|39/40 NO-GO・1|69|[JSON](../independent-control-p3-1-stage2-f05-f06/evidence.json) · [手順](../../../audit/control-p3-1-stage2-f05-f06/README.md)|7604090c4a938c705b63ff483b0fe5ebe9c5c5ae|
|[#29](https://github.com/miosync-masa/NSAD-Control/pull/29) 16dd7e0|28d3d31|42/42 GO・0|71|[JSON](../independent-control-p3-1-stage2-f07/evidence.json) · [手順](../../../audit/control-p3-1-stage2-f07/README.md)|5b67803dd5d685d9603c83feb9e4a3c06ee73a72|

## 保証の範囲

- 独立確認は Standard、Linux 実 ext4 と容量制限付きカーネル tmpfs で監査した条件に限定する。分割 JSONL 正本、再構築可能な SQLite、世代別の読取り、発番と所有権、復元時の全行再演算を含む。I-19 の有界性は固定モデル・特徴幅・同時実行数・配備前のタグ種類数と最大バイト長の上限を前提とする。ディスク使用量と実用上の予算適合性は別に扱う。
- [固定 NSAD](../../../deploy/nsad_pin.json) は `cc892877e63a3080b7bddf575c0b965f155cbbb3`、wheel SHA-256 は `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`。配布物とインストール由来、RECORD の SHA-256 付き84ファイルを照合した。
- 実 Optimized の独立検証、実機電源断、ブロックデバイスの揮発書込み消失、その他 FS は承認外。開発側の実行結果、SIGKILL、統合環境での再集計によりこの範囲を広げない。手動保存 timeline の有界化、100万行定常耐久・正式性能ゲートは後続 Stage に残る。

## Stage 3 への引継ぎ（未実装）

1. **CP3-S3-H01**　自動再送の導入前に、operation_id による冪等な重複排除と結果照会を用意する。未応答と未確定を区別する。
2. **CP3-S3-H02**　/ws/v2 は有界な末尾同期とする。旧 /ws での冷間全件同期は監査の34,334行で25.62秒だった。
3. **CP3-S3-H03**　/api/v2 ページングと /ws/v2 も事前の状態照会に依存せず Admission.require_read を使う。世代別 Projection の失効、共有4枠、送信期限と非同期解放を維持する。

## 凍結点の検証

リポジトリ直下で、対象タグの checkout と固定 wheel 導入済み環境を使用する。

```bash
git rev-parse 'control-p3.1-stage2^{commit}'
git tag -n99 -l control-p3.1-stage2
git diff --name-only 5b67803dd5d685d9603c83feb9e4a3c06ee73a72 control-p3.1-stage2
sha256sum --check docs/qa/control-p3-1/stage2-audit.sha256
python -m pytest -p no:cacheprovider -q audit/control-p3-1-stage2*/test_*summarizer.py
```
