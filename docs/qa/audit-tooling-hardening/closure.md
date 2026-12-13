# PR #25・#31 監査基盤の正式閉鎖

## 受入決定

Control-P1.1 と Control-P2 の監査集計器を **Standard 限定**で受け入れた。
[独立監査報告書](../independent-control-p25/report.md) と
[判定原本](../independent-control-p25/evidence.json) の判定は **CONDITIONAL GO（38/42、終了コード 3）**。
不合格 D39〜D42 は全て宣言済みで、未宣言の不合格、Critical、Major はいずれも 0 件。
下記の処置は監査後の決定であり、監査時点の不合格や記録を変更しない。

| 統合順 | 対象 HEAD | main へのマージコミット |
|---|---|---|
| [#25](https://github.com/miosync-masa/NSAD-Control/pull/25) 監査基盤 | `0e8dfb0a7036132ce2de616e4b0a3bd29be99e24` | `e4732d84170e861ea9c3030b9de96d720fdc9572` |
| [#31](https://github.com/miosync-masa/NSAD-Control/pull/31) 独立監査 | `bbc6a960452119980f66755fd8ca17716eb637de` | `67f61337203af4e01622578759af57314e5acb9e` |

基準 main は `7ce2dfb58adc5981b53619c812fe867c3b006e3d`。正式タグ `control-p3.1-stage2` の参照先を維持した。
[#25 の CI](https://github.com/miosync-masa/NSAD-Control/actions/runs/49100367545) と
[#31 の CI](https://github.com/miosync-masa/NSAD-Control/actions/runs/49104819229) はともに backend・frontend 成功。
#25 統合後に #31 の base を main に変更し、差分が同一の監査資産 37 ファイルに限られることを確認して Ready に変更し、統合した。
本件に製品コード変更、Stage 3 実装、Optimized の独立承認は含めない。

## 所見と処置

### P25-01（D39）件数の訂正

受入に用いた証拠を次の単位で区別する。各行を足し合わせない。開発者が申告した「35 件」は台帳との対応が独立に確認できず、受入証拠から除外した。

| 証拠 | 件数 | 確認内容 |
|---|---:|---|
| [既存 CLI 台帳](../independent-control-p25/raw/case_inventory.json) | 25 件 | CLI-01〜CLI-25 の識別子と期待値が修正前後で一致 |
| [独立非回帰](../independent-control-p25/raw/cli_nonregression.json) | 16 試行 | 2 集計器 × 4 引数条件 × 修正前後。終了コード・総合判定・承認経路の差分 0 |
| [独立経路適格性](../independent-control-p25/raw/routes_matrix.json) | 28 試行 | 14 ケース × 2 集計器。矛盾の拒否と Standard 限定の受理を確認 |

### P25-02（D40）HOLD 継続

独立監査ホストは Intel Xeon で、Standard フォールバック時の 134/134 を OpenBLAS 1・2 スレッドで確認した。
AMD EPYC 9V74 の実 Optimized 選択時の修正前 129/130、修正後 134/134 は[開発者報告](f04-f05.md)。
この環境での独立再現は未実施。CPU 適格性、実行環境適格性、実経路選択、開発者証拠の整合性は独立監査完了を意味しない。
実 Optimized は承認しない。

[将来課題](report.md) の FUT-OPT-01（実行・生成主体の来歴）、02（実行 ID・コミット・wheel・環境の束縛）、03（全必須ケースの実経路証明）、04（開発者証拠との分離）、05（完全性と出所真正性の区別）を独立監査に引き継ぐ。

### P25-03（D41）運用

[監査時点の #25](../independent-control-p25/raw/pr_state.json) は独立監査待ちの間も非 Draft だった。
今後は独立監査待ちの PR を原則 Draft で維持し、正式承認後に Ready へ変更する。

### P25-04（D42）レビュー対応

- [P1 への返信](https://github.com/miosync-masa/NSAD-Control/pull/25#discussion_r4903834160) に修正とケース L の結果を記録した。入力が独立完了を申告しても承認経路は Standard のみ。
- [P2 への返信](https://github.com/miosync-masa/NSAD-Control/pull/25#discussion_r4903834323) に修正と[入れ子の型検証](../independent-control-p25/raw/nested_types.json)を記録した。型違反は終了 2、同型の値不一致は終了 1、無変更の対照は終了 0。

両スレッドは返信後に解決し、GitHub で解決済みを確認した。[監査時の記録](../independent-control-p25/raw/review_threads.json) は当時の未解決状態を保持する。

## 静的検査の比較基準

Ruff 0.17.6 の `ruff check . --output-format=concise` を各ツリーのルートで実行した。
基準 main は 157 件、#25 監査対象 HEAD は 86 件、#25 統合後と #31 統合後はともに 164 件。
統合後の指摘集合は基準 main と #25 HEAD の指摘集合の和集合に完全一致し、統合作業に起因する追加は 0 件だった。
一方、**基準 main 単独との比較では 7 件増加しており、この比較での非増加は未達**。
内訳は #25 の集計・診断・試験コードにある EXE001 が 3 件、RUF100 が 3 件、SIM102 が 1 件。
独立監査が比較した F04・F05 修正対象 4 ファイルの 6 件は維持され、backend での CI 用 Ruff は 0 件。
本閉鎖では承認された実装と監査証拠を変更しない。
