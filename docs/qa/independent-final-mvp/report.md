# NSAD-Control MVP 最終独立受入監査

**判定はGO。** 対象は最終main `2f2470f9cd8113cdccaec636a54439d9c13c711f`。PR #8の最終HEAD `5a08212afc1ce5b8181960d3a3a4867c8d9eb0ec` と同一ツリー。前回の残存Majorと公開スナップショットのP2を閉じた。承認対象はループバック専用・合成データのデモ／シャドーモードMVP。Alibaba、共有ネットワーク配備、実設備での検出性能、長期運用性能、電源断時の耐久性、最終検査後の外部並行更新は未評価。 [対象main](https://github.com/miosync-masa/NSAD-Control/commit/2f2470f9cd8113cdccaec636a54439d9c13c711f) · [PR #8](https://github.com/miosync-masa/NSAD-Control/pull/8) · [前回監査 #12](https://github.com/miosync-masa/NSAD-Control/pull/12)

Standardと実OptimizedをAMD EPYC 9V74、Python 3.13.18で実行し、CORE・Phase 2双方の実経路を照合した。最終mainのGitHub Actionsはbackend、frontendとも成功。 [CI](https://github.com/miosync-masa/NSAD-Control/actions/runs/48566400294) · [機械可読記録](evidence.json) · [再実行手順](../../../audit/final-mvp/README.md)

## 最終差分の受入

| 確認項目 | 結果 |
|---|---|
| #12の残存Major、`1025f99` | **解消**。無変更の独立ハーネスで、初回がHEALTHY、欠損後の再検査がMISSING。後続の掃除・鍵準備の呼び出しは0。破損鍵、未完了ステージング、一時ファイルを含む全ツリーのパス、inode、内容、サイズ、権限、mtimeの差分はゼロ。全9操作が409。 |
| Chromium上の起動途中停止 | **合格**。同じタイミングで欠損させたサーバーに実Chromiumで接続し、停止理由、操作と復元の無効化、クリック時のPOST 0件、画面確認後の全ツリー差分ゼロを両経路で確認。 |
| 公開済みスナップショット、`5a08212` | **解消**。前方シークと32行バッチの各処理で、内部head 335・通知CORE 2／Phase 2 1の時点にワーカーを止めた。最終mainのRESTは各3回ともhead・配信数330、通知0／0。ネストした状態別件数を含む公開セッション全体と、保持した旧スナップショットは完了後も同じ。 |
| 処理完了後のREST／WS | **合格**。処理中の新しいWS接続はhello以降、ロック解放まで観測・状態を送らない。解放後はシーク342、バッチ362へ更新し、RESTとWSのセッション全体・レコード列が一致。RESTのレコード列から再集計した通知と状態別件数も一致した。 |
| 修正前の並行試験対照 | **期待どおり失敗**。deepcopy追加前の `1025f99` で同じハーネスを使うと、両処理でhead 330のまま配信数335と通知2／1がRESTへ漏れ、保持した参照も変化した。 |

[独立並行試験](../../../audit/final-mvp/concurrent_publication.py) · [同時点の集計に関するP2](https://github.com/miosync-masa/NSAD-Control/pull/8#discussion_r4869376647) · [再検査後のChromium停止画面](stop-after-recheck.png)

## 状態遷移モデル I-1〜I-8

| 不変条件 | 判定と今回の根拠 |
|---|---|
| I-1 観測位置とタイムライン | 並行試験で途中の公開状態を保ち、確定後は連続したREST／WSの行列とhead、集計が一致。 |
| I-2 終端と途絶の境界 | 最終mainの状態機械走査・有限終端回帰で合格。 |
| I-3 発番と不信時の停止 | 新規rev 0、健全な別プロセス復元ではrev 2→3。観測と制御ログを両方0から同期し、旧6操作はすべて409。不信時は開始・復元・操作を拒否し、監査 #12の起動途中欠損でも保存領域を維持。 |
| I-4 操作ログの起点・連番 | 手動・台本保存の別プロセス復元、制御ログの再送と状態機械走査で合格。 |
| I-5 リビジョン・行の順序 | 最終mainの状態機械走査で合格。制御ログの検証・保存形式は差分基準から不変。 |
| I-6 疎な履歴と位置の範囲 | 再検証で現リビジョンのログが空の途中台本保存を受理。旧リビジョンの履歴を維持した。 |
| I-7 再演算等価性 | 状態機械走査で照合。数値出力・前処理・観測アダプターは既存のオラクル証拠を継承。 |
| I-8 保存の公開・復元・不整合拒否 | 正規の手動37件・台本3件・内部自動基点63件と、不整合拒否6件を各経路で確認。 |

両経路で状態機械走査は各130遷移・失敗0。手動保存は行700・制御ログ4件、台本保存は行360・ログ2件を別プロセス復元後にWebSocketで全件再送し、RESTと照合した。 [状態遷移モデル](../../state_transition_model.md)

## 製品同一性と証拠の継承

| 証拠 | 継承／再実行 |
|---|---|
| 独立オラクル各92,445比較／7シナリオ／不一致0 | **継承**。NSADソース `cc892877e63a3080b7bddf575c0b965f155cbbb3`、生成wheel SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`、観測アダプター・配備・シナリオ・依存ロックが一致。エンジン入力、観測出力、数学・閾値に差分なし。差分は起動時の停止と公開スナップショットのコピー。 [前回数値証拠](https://github.com/miosync-masa/NSAD-Control/pull/10) |
| 状態機械各130遷移 | **最終mainで再実行**。起動・公開状態の変更は状態機械の観測対象。既存ハーネスの判定を維持し各130遷移・失敗0、健全再起動1件、停止拒否4件を各経路で確認。 |
| Chromium各7シナリオ | **従来の画面・操作の証拠を継承し、変更影響を対象再実行**。ac60bd6以降はフロントエンド、観測イベント、WSの送受信実装に差分なし。以前の7シナリオの通常表示・操作結果を継承し、停止診断・無効化は最終mainのChromiumで再確認。更新された集計の公開境界は実REST／WSで独立再実行した。 [既存画面証拠](https://github.com/miosync-masa/NSAD-Control/pull/10) · [停止画面と両経路の前回結果](https://github.com/miosync-masa/NSAD-Control/pull/12) |

## 既存監査指摘の閉鎖

| 指摘 | 最終状態 |
|---|---|
| #2 C01・M02 保存整合性と検証情報 | 閉鎖済み。異なる位置・系列、再封印した行3の混在、ペイロード宣言・型異常の拒否証拠を継承。最終mainの状態走査・回帰も合格。 [再現と閉鎖](https://github.com/miosync-masa/NSAD-Control/pull/6) |
| #2 M01・M03 WS再同期と旧操作・競合 | 閉鎖済み。既存のロック・旧対象拒否に加え、最終mainで別プロセス全件再同期と旧6操作の409、並行処理の状態整合を確認。 [既存根拠](https://github.com/miosync-masa/NSAD-Control/pull/4) |
| #2 M04・M05・M06 診断と復旧の返却時点、断線時履歴、終端通知 | 閉鎖済み。実NSADの観測時点と独立Chromium照合の証拠を継承。 [閉鎖記録](https://github.com/miosync-masa/NSAD-Control/pull/4) |
| #2 M07・M08 ループバック境界と由来不一致拒否 | 閉鎖済み。REST／WS境界と不一致時の拒否結果、固定wheelの同一性を継承。 [閉鎖記録](https://github.com/miosync-masa/NSAD-Control/pull/4) |
| #2 m01〜m05 診断ラベル、欠落推定、識別子、Gate 2項目、依存・CI固定 | 閉鎖済み。 [閉鎖記録](https://github.com/miosync-masa/NSAD-Control/pull/4) |
| 追加MinorのDパネル、Gate 2作業数と判定の区別 | 閉鎖済み。選択行までの警報集計、作業0・Stage 2正値6例と厳密ゼロの表示を継承。 [集計](https://github.com/miosync-masa/NSAD-Control/pull/5) · [Gate 2](https://github.com/miosync-masa/NSAD-Control/pull/10) |
| 追加Majorの初回鍵中断、保存中断、失敗時head整合 | 閉鎖済み。SIGKILL・I/O障害の独立証拠を継承。 [閉鎖記録](https://github.com/miosync-masa/NSAD-Control/pull/6) |
| #6 後方シーク直後の手動保存、#7 シーク途中の台本保存 | 閉鎖済み。手動・台本保存の途中・別プロセス復元を状態走査・既存試験で再確認。 [手動保存](https://github.com/miosync-masa/NSAD-Control/pull/7) · [台本保存](https://github.com/miosync-masa/NSAD-Control/pull/9) |
| #9・#10 発番記録の単回・連続欠損、#11 停止時の破損鍵 | 閉鎖済み。発番・復元・操作を停止し、通常と将来mtime、連続欠損・複合障害で保存領域を保全。 [前回条件](https://github.com/miosync-masa/NSAD-Control/pull/11) |
| #12 再検査でMISSINGを検出した後の掃除・鍵置換、PR #8のP2 | **最終mainで閉鎖**。無変更の発番再検査ハーネス、Chromium、前方シークと32行バッチの独立並行試験で確認。 |

最終差分に関係するバックエンド回帰試験は各経路25件成功。Ruff、pip check、製品の型検査とフロントエンドビルドも成功した。監査PRの変更は報告・記録・独立検証コード・画面証拠で構成した。
