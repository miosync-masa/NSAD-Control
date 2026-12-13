# Stage 2 F07　状態照会に依存しない履歴の入場検査

[Carbon #28](https://github.com/miosync-masa/NSAD-Control/pull/28) の独立判定は **NO-GO** のまま。提出済みの生証拠を集計し直すと 39/40、終了値 1。監査器自己試験は 180 件成功。これは原判定の再現であり、以下の開発確認を原証拠に上書きしていない。初回の監査器作業コピーには deploy、次に固定 wheel が不足し、由来ゲートで失敗した。両方を同じ版から配置して再実行した。

## 原因・変更範囲

従来は状態照会が先に停止を検出した場合だけ、メモリ上の停止検査で拒否できた。さらに HTTP 入場時には Runner のロック取得自体が所有権検査のスキップ条件だった。移動後の読出し例外は索引破損と誤分類された。

[許可行列](stage2-f05-f06.md) は維持。I-3、I-9、I-14、I-20、I-22 の適用点を次のようにそろえた。

- 全稼働世代が共有する Admission で、新規入場時に停止ラッチ、ルートの所有権、発番記録の現物、再度の所有権を検査する。発番下限は唯一の発番者が起動・発番時に検査した履歴と発行済み最大値から取る。読出しで全保存を走査せず、並行発番中の値を読出し側から公開しない。
- 新規の観測・操作ログ、両 EXPORT は応答開始前に 409、履歴 WS は accept 前に 1013 で拒否する。直接の単行、スライス、範囲、snapshot、イベント、確定時計も同じ入口を通る。状態診断は残す。WS の 1013 は ASGI の拒否コード。実ネットワークでの upgrade 拒否は HTTP 403 になり得る。
- 所有権喪失時は既存 pin でも次行を渡す前に中断する。移動だけでは世代の read_fault を立てない。純粋な後続書込停止では健全な既存 pin を旧確定端まで許可する。共有索引・正本の破損時は該当世代を失効させる。検査後の外部操作と既送信バイトの取り消しは保証しない。
- Runner から共有 RLock の順を維持し、送信待ち中に保持しない。読出し 4 枠・送信期限 30 秒・HMAC・auto 時計参照・再演算規則・固定 wheel は変更なし。

## 対照

[機械可読記録](stage2-f07.json) の before は dadbbd0、after は 23aba9a。AMD EPYC 9V74、overlayfs。Standard と実 Optimized で各々同じ結果。#28 の F05 プローブは無変更。内部で使う #27 の旧対照 aa53c50 はプローブ既定の Standard。新旧の比較対象は外側の実行ごとに切り替えた。

|事前ポーリングなし|修正前|修正後|
|---|---|---|
|発番記録欠損・破損・巻戻り|各4経路 HTTP 200、キャッシュ読出し成功|各4経路 409、直接拒否、理由を識別|
|ルート移動、records または EXPORT が最初の HTTP|200 後に途切れ、偽の読出し破損|初回から 409、OWNERSHIP_LOST、read_fault なし、旧パス書込ゼロ|
|欠損時 WS|hello 後 1011|hello なし 1013|
|#28 F05 プローブ|3/4|4/4|

409 の応答長は診断本文を含む。実 TCP プローブには内部読出しが HTTP に先行するケースもあるため、別途各経路を毎回独立した最初の操作にした。4 状態 × 12 経路と既存 pin のルート移動・置換の計 50 試験が各経路で成功。#27 の純書込停止時 128/128 行、#28 F06 4/4 も成功。F01・F02 の拡張行列は成功。F03 は overlayfs の注入と SIGKILL の結果のみ参照可能。実 ext4 はなく、隔離 tmpfs は uid_map が読取専用、権限を変えた再試行でも mount が拒否されたため両経路の F03 集約 false を保持した。物理電源断も未実施。

並行負荷下で 3 走の p50 の中央値を計測した。単位は µs。128 行は全件の合計。追加のファイル検査と行ごとの所有権照合にはコストがあり、負荷が一定でないので差の全量を製品変更に帰属できない。個別値と p99 は JSON、全件回帰・A04・CI の最終記録は [PR #24](https://github.com/miosync-masa/NSAD-Control/pull/24) を参照。

|経路|入場|キャッシュ単行|128 行|
|---|---:|---:|---:|
|Standard|7.27 → 34.33|74.67 → 142.72|4650 → 9367|
|Optimized|7.47 → 34.61|81.25 → 143.55|8526 → 7141|

## 再現

固定 wheel を導入した環境で、Q を #28 の 96b1f8e の展開先、PRE を aa53c50 の展開先、SRC を比較対象コミットの展開先とする。各展開先には deploy も含める。下記は修正版から実行。各出力先は新規とする。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
A="$Q/audit/control-p3-1-stage2-f05-f06"
B="$Q/audit/control-p3-1-stage2-closure"
out=$(mktemp -d)
for route in Standard Optimized; do
  export NSAD_GATE1_PATH="$route" PYTHONPATH="$SRC/backend"
  python "$A/probe_f05_admission_and_projection.py" --pre-worktree "$PRE" \
    --work-dir "$out/work$route" --output "$out/probe$route.json"
  python docs/qa/control-p3-1/measure_f07.py "$B/probe_closure_f01_f04.py" "$out/time$route"
done
PYTHONPATH="$PWD/backend" python -m pytest -q backend/tests/test_stage2_unpolled.py
```

両経路の実選択は計測スクリプトで Core と Phase 2 の execution_path を検査する。最終閉鎖は Carbon の独立再監査に委ねる。Stage 3 には進まない。
