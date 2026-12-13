# Stage 2 停止と履歴の読出し（F05 / F06）

## 実装前に固定した許可行列

対象は Stage 2 の分割履歴。I-14、I-18、I-20、I-22、[F04](stage2-closure.md) と [Carbon #27](https://github.com/miosync-masa/NSAD-Control/pull/27) §1.3 に従う。○は既存の検査・枠・権限を満たす場合、×は拒否。HTTP は新規 records / control-log、EXPORT は両 JSONL、WS は履歴の接続・再同期。内部列は直接の新規 snapshot・単行・範囲・時計アクセス。状態列は health / system / session と公開済み保存一覧。復旧列は稼働中の復元・再起動 POST と次の所有者による復旧を分ける。

|理由|観測|保存|新pin|既存pin|HTTP|EXPORT|WS|内部|状態|復元・再起動POST|別起動|
|---|---|---|---|---|---|---|---|---|---|---|---|
|正常|○|○|○|○|○|○|○|○|○|○|再検査|
|後続履歴書込失敗で停止|×|×|×|旧端まで|×|×|×|×|○|×|再検査|
|正本破損検出|×|×|×|当該世代中断|×|×|×|×|○|×|認証必須|
|共有派生索引破損検出|×|×|×|当該世代中断|×|×|×|×|○|×|正本から再構築|
|永続化結果不確定|×|×|×|旧端のみ※|×|×|×|×|○|×|再同期必須|
|所有権喪失|×|×|×|同一性必須※|×|×|×|×|○|×|取得し直す|
|発番不信|×|×|×|旧端のみ※|×|×|×|×|○|×|発番検査必須|
|競合敗退・起動時停止|×|×|×|なし|×|×|×|×|○|×|再検査|
|その他既存の停止|×|×|×|旧端のみ※|×|×|×|×|○|×|再検査|

※ これらの既存pinの一律失効は既存仕様に明記がない。既存の F04 通り、書込み側の停止だけで読取りの破損を推定しない。取得済み範囲の検証を継続し、同一性検査・正本・索引の異常が判明すれば中断する。送信済みの行は取り消せない。WS は更新ごとに新規範囲を求めるため継続対象外。状態照会は最後の公開点を返す。単発の保存 ABORTED (503) や不正リクエストはそれ自体で停止状態ではない。起動時にセッションが存在しない場合の診断通知を履歴配信と混同しない。所有権喪失後は保存領域に書き込まない。

## 同期設計

発番停止と履歴の入場を同じラッチに結び、読取り破損は該当する世代の接続単位で単調に追加する。先に書込停止した場合も後の破損を見落とさない。新規 pin は端と許可を一緒に取得し、以後は行・イベントを渡すごとに読取りの健全性を確認する。再開時は新しい所有者が既存の全検査を実行する。

Runner の非同期ロックから同期ロックの順。同期ロックから Runner へ逆に入らない。SQLite の同一接続では SQL と対応する時計件数・指紋・未確定分を同じ再入可能ロックで扱う。全時計照合は固定した追記専用接頭辞を有界ページで取得し、ハッシュ計算・ファイル読出し・yield・低速送信にロックを持ち越さない。

内部列の時計は確定済み座標を指す。Carbon の F02 境界試験に従い、破損検出前に RAM にあった未確定バッチの座標は locate で診断可能。SQLite 参照、新規追加、確定、公開には使用できない。

## 修正内容と再現

- 入口は RevisionCounter と Session の全世代が共有する Admission。停止理由は traceback を保持せず記録する。Clock は共有 Projection に障害を通知し、同一世代の既存読取りを失効させる。停止後にラッチを手動で解除しない。HTTP 409 はヘッダー前に限り、送信開始後は中断する。WS の新規入場は 1013、稼働中の履歴配信は 1011 で閉じる。セッション未開始時の診断用 WS は維持する。GET /api/session の revision_state と history_access で理由、破損、ASGI 読出し枠使用数を確認できる。読出し枠はクライアントの close 完了時点で解放済みとは限らない。
- Index.lock は Admission の RLock。locate → coordinate や state → 長さ参照の再入が可能。自己完結保存は件数と累積 SHA-256 を同時に固定し、追記専用範囲を128件ずつ取得してロック外で照合する。途中で書込みが停止しても検証を完了し、破損が分かれば既存 pin も失効させる。停止後に保存側へ結果を渡さない。auto では元の累積指紋の参照だけで SQL を発行しない。保存形式・固定 wheel・署名・再演算・200行周期は変更しない。
- [追加13試験](../../../backend/tests/test_stage2_admission.py) は発番・所有権等の停止、4経路のHTTP、WS、再起動、直接pin、停止とpinの両順序、自己完結照合中の追記と破損、低速送信、auto の SQL 不発行を含む。競合試験ではバリアで順序を固定し、枠の解放をサーバー側で確認する。4枠上限・30秒送信期限は不変。
- [機械可読結果](stage2-f05-f06.json) の before / after は #27 の関数をバイト変更なしで呼び出した出力。両経路で state・coordinate の破損検出後に既存pinが返した残行は各99→0。直接pinも拒否。保存結果不確定後の新規 records / EXPORT は 200→409。単純な書込失敗では128行完走を維持。A01 と F01/F02 拡張試験も成功。F03 は overlayfs で4箇所の障害、5箇所の SIGKILL、孤立物と公開世代破損を検査。元のキー real_ext4_faults は試験名で、実 ext4 は未実行。tmpfs は通常環境で uid_map、隔離再試行で mount が拒否され、F03 総合は false のまま。物理電源断の保証を含まない。
- 初回開発時、送信開始後の例外まで HTTP 変換して F01 が異常終了し、また未確定 RAM 座標まで停止して F02 の対照が失敗した。変換を pin 受付時に限定し、未確定 RAM の診断を維持して再実行した。追加試験の一時バリアは再読込み前に解除した。監査器自体の試験は固定 wheel を参照できる環境で初回50件・閉鎖61件成功。原証拠に対する判定は35/36、終了1、NO-GOを維持する。

リポジトリ直下から、別作業領域に監査ファイルを展開して実行する。比較時は同じ wheel と deploy の下で PYTHONPATH に指定する backend を基準版と修正版に切り替える。下記スクリプトはプローブの SHA-256 と同一カタログの両エンジン実経路を先に検査し、元の _run_f04_expanded_async の pass から終了値を導出する。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
q=docs/qa/control-p3-1
d=$(mktemp -d)
git fetch origin pull/27/head
git archive a1958250e9171845fab27b122b5b960013170643 audit/control-p3-1-stage2-closure | tar -x -C "$d"
git archive aa53c505c4c86dbde49af10c3750b16989845c45 backend deploy | tar -x -C "$d"
for r in Standard Optimized; do
  for side in before after; do
    dir=$PWD
    if [ "$side" = before ]; then dir=$d; fi
    PYTHONPATH="$dir/backend" .venv/bin/python "$q/recheck_f05.py" \
      "$d/audit/control-p3-1-stage2-closure/probe_closure_f01_f04.py" "$d/$side-$r" "$r"
    # before は終了1、after は終了0を期待。出力 JSON も確認する。
  done
  PYTHONPATH=backend NSAD_GATE1_PATH=$r .venv/bin/python -m pytest backend/tests -o addopts='' -q
done
```

局所性能の再現には #27 の probe_closure_hmac_perf.py の --internal-worker を使用する。各版の backend を PYTHONPATH に指定し、--catalog に検証済み m_384 配備、--work-dir に空の作業領域、--label に版と経路の固有名、--trial-index に反復番号、--output に各回別のJSONを指定する。8f5822c 用の比較判定器を別の基準版に流用しない。追加の実測値と CI は PR #24 の追記を参照。独立承認・Stage 3 着手・マージは行わない。
