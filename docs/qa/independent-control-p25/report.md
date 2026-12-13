# NSAD-Control PR #25（F04 / F05）独立差分閉鎖監査

| 項目 | 値 |
| --- | --- |
| 監査対象 | `miosync-masa/NSAD-Control` PR #25 `fix/audit-summarizers-and-cli-contracts` → `main` |
| 監査対象 HEAD | `0e8dfb0a7036132ce2de616e4b0a3bd29be99e24` |
| F04/F05 修正コミット | `99443eadf1e8f838bd511aac977fab60c7d34841` |
| 差分基準（修正前） | `7aa429ad90e66ce0a789b996139ecc693d3116b2` |
| マージベース | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 統合確認に用いた `main` | `7ce2dfb58adc5981b53619c812fe867c3b006e3d`（正式タグ `control-p3.1-stage2` と同一コミット） |
| 監査ホスト | Intel(R) Xeon(R) Processor @ 2.10GHz / `nproc` 1 / Linux 6.18 / glibc 2.39 / OpenBLAS SkylakeX |
| 固定 wheel | `lambda3_detector-0.1.1-py3-none-any.whl` SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0` |
| 承認範囲 | **Standard 経路のみ**（本監査でも拡大していない） |

## 判定：CONDITIONAL GO（終了コード 3）

ゲート **42 件中 38 件合格・4 件が設計どおり不合格**、未宣言の不合格 0 件。F04・F05 の閉鎖、および
Codex の P1・P2 指摘の閉鎖は、黒子側で独立に書いた期待値によって支持します。不合格 4 件は
下記の所見 4 件に 1 対 1 で対応し、うち 1 件は保留（HOLD）として維持します。Major・Critical は
ありません。

本監査は **Standard フォールバック環境での確認**です。監査ホストの CPU は Optimized 経路に非適格で、
開発側が AMD EPYC 9V74 上で報告した「実 Optimized 選択環境 134/134」および修正前の「129/130」は
再現できていません（所見 P25-02）。

## 開発側申告と独立確認の対照

| 申告 | 独立確認 | 結果 |
| --- | --- | --- |
| 実 Optimized 選択環境 134/134 | 監査ホストが非適格のため再現不能 | ⚠ 保留（P25-02） |
| Standard フォールバック環境 134/134 | 1 スレッド **134 passed**、2 スレッド **134 passed**（いずれも終了 0） | ✅ 一致 |
| Stage 2 非回帰 251/251 | `main` との一時統合ツリー上で **251 passed** | ✅ 一致 |
| 既存 35 ケースの判定維持 35/35 | 判定維持そのものは独立に確認。ただし **台帳のケース件数は 25 件**（`CLI-01`〜`CLI-25`、base/head 同一） | ⚠ 件数不一致（P25-01） |
| 監査証拠ダイジェスト 86/86 | `docs/qa/control-p3-1/stage2-audit.sha256` を `sha256sum --check` で **86/86 OK** | ✅ 一致 |
| 固定 wheel 84/84・SHA 一致 | `deploy/nsad_pin.json` と wheel 実体・PEP 610 記録の三者が一致、インストール済 **84/84 検証** | ✅ 一致 |
| `main` との競合なし | `git merge-tree --write-tree` が競合報告なしでツリーを生成 | ✅ 一致 |
| GitHub Actions | `frontend` / `backend` ともに `success`（2/2） | ✅ 一致 |
| 既存 Ruff 指摘 6 件は修正前後で不変 | `7aa429a` / `99443ea` / `0e8dfb0a` の全 86 件が**完全一致**。変更された 4 つの Python ファイル上はちょうど **6 件** | ✅ 一致 |
| 製品コード・正式タグ・既存監査証拠は未変更 | 変更 11 経路すべてが `audit/` と `docs/qa/audit-tooling-hardening/` の配下。保護対象 8 区分すべて差分 0。正式タグは `main` の HEAD を指したまま | ✅ 一致 |

修正前（`7aa429a`）の契約スイートは、本監査ホストでは **130 passed（終了 0）** で、開発側が報告した
「1 スレッドで 129/130」は再現しませんでした。当該失敗は Optimized 適格な CPU を要するため、
修正前の状態は本監査では未検証のまま残ります（P25-02 に含めて保留）。

## F04 の閉鎖根拠 — 実際の経路選択結果に基づく自己検証

両集約器（`audit/control-p1-1/summarize.py`・`audit/control-p2/summarize.py`）の **実 CLI** に対し、
経路と適格性の組み合わせ 14 ケースを流しました（14 × 2 = **28 試行、すべて事前に書いた期待どおり**）。
期待値は製品側の試験からではなく、引き継ぎ文書が述べる契約から独立に起こしています。

| ケース | 投入した記録 | 期待 | 結果 |
| --- | --- | --- | --- |
| A | 適格・両エンジン Optimized | 受理（Standard のみ） | ✅ |
| B | 適格なのに両エンジンが Standard へ後退 | 拒否 | ✅ NO-GO |
| C | 適格・Core だけ Optimized | 拒否 | ✅ NO-GO |
| D | 適格・Phase 2 だけ Optimized | 拒否 | ✅ NO-GO |
| E | 非適格なのに両エンジン Optimized | 拒否 | ✅ NO-GO |
| F | 非適格で片側だけ切替 | 拒否 | ✅ NO-GO |
| K | 記録上の「後退なし」旗が実経路と矛盾 | 拒否 | ✅ NO-GO |
| L | 記録が「独立 Optimized 監査は完了済」と主張 | 受理するが Standard のみ | ✅ `independent_audit_completed: false` のまま |
| M | 後退したホストに「実行・監査済」判定文字列 | 拒否 | ✅ NO-GO |

拒否はいずれも `verdict.failed_checks[].detail` に矛盾箇所を名指しします。たとえばケース B は
`d3.core_execution_info.path when genuine_optimized_eligible=True: expected 'Optimized', got 'Standard'`。
受理された全試行で `approved_routes == ["Standard"]`・`independent_audit_completed == false`・
`independently_executed == false` が保たれており、**適格性も開発側の自己申告も承認範囲を広げません**。

## F05 の閉鎖根拠 — CPU 適格性と実行環境適格性の分離

| ケース | `host_cpu_eligible` / `host_runtime_eligible` | フォールバック理由 | 結果 |
| --- | --- | --- | --- |
| G | true / false | 「CPU は適格、実行環境は非適格のため Standard にフォールバック」 | ✅ |
| H | false / false | 「CPU は非適格のため Standard にフォールバック」 | ✅ |
| N | null / false（旧記録・CPU 単独測定なし） | 「CPU 単独の適格性は未記録、Standard にフォールバック」 | ✅ |
| I | `cpu_model_eligible=false` なのに合成判定 true | — | ✅ 矛盾として NO-GO |
| J | `runtime_environment_eligible` が合成判定と不一致 | — | ✅ NO-GO |

三通りの帰属が言葉のうえでも区別され、旧記録を「非適格」に塗り潰していないことを確認しました。

## Codex レビュー指摘の閉鎖

**P1（`audit/control-p2/summarize.py:620`／Optimized 承認前に監査実行を要求せよ）** — 閉鎖を支持します。
`validate_d3_host_routes_diagnostic()` は `independent_audit_completed` と `independently_executed` を
**無条件に false** で返し、開発側記録の主張は `recorded_*` に分離して保持するだけです。ケース L が
これを実挙動として裏づけます。

**P2（`audit/verdict_gate.py:348`／比較対象コンテナ内部の厳格な型）** — 閉鎖を支持します。指摘された
置換そのもの（`docs/qa/independent-control-p2/raw/qa_f3_h_http_and_perf.json` の
`checkpoint_midpoint_17166.restored_from.identity_match`、原値 `{"core": true, "phase2": true}`）を
使い捨てコピーへ注入したところ、

| 置換 | 結果 |
| --- | --- |
| `{"core": 1, "phase2": 1}` | 終了 2・INDETERMINATE（`f3h.rf.identity_match.core: expected strict type bool, got int (1)`） |
| `{1.0, 1.0}` / `{"true", "true"}` / `{True, 1}` | いずれも終了 2・INDETERMINATE、同様に該当フィールドを名指し |
| `{false, false}` | 終了 1・NO-GO（`p2.qa_f3_h_midpoint_restore_and_http`） |
| 無改変 | 終了 0・GO |

型強制で GO が出るという報告された挙動は再現せず、4 通りすべてが fail-closed で拒否されます。
なお未改変のツリーが GO のままであることも併せて確認しており、拒否が探針側の副作用でないことを
担保しています。

## 所見

| ID | 深刻度 | 内容 |
| --- | --- | --- |
| **P25-01** | Minor | 引き継ぎの「既存 35 ケースの判定維持 35/35」の **35 という件数が台帳と一致しない**。`audit/test_summarizer_contracts.py` の CLI 判定ケース台帳は `CLI-01`〜`CLI-25` の 25 件で、base と head で同一（識別子・期待タプルともバイト一致）。判定が維持されていること自体は、黒子側が両集約器の実 CLI を 4 通りの引数集合で修正前後に流し、終了コード・総合判定・承認経路の三つ組がすべて不変であることを独立に確認済み（8 ケース × 2 = 16 試行、差分 0）。受入証拠の件数は追跡可能であるべきで、35 の出所は特定できなかった。 |
| **P25-02** | Observation（**保留**） | **実 Optimized 選択環境の数値を独立再現していない。** 監査ホストの CPU が Optimized 経路に非適格のため、「実 Optimized 選択環境 134/134」も修正前の「129/130」も再現できない。両者は開発側報告のまま保留とし、承認範囲は Standard に限定して維持する。 |
| **P25-03** | Minor | **独立監査待ちの PR が Draft ではない。** PR #25 は `state: open` / `draft: false` / `mergeable_state: clean` で、マージ禁止の合意があるにもかかわらず、誤ってマージされることを機械的に妨げるものがない。 |
| **P25-04** | Observation | **Codex の 2 件のレビュースレッドが未解決のまま。** 挙動としては上記のとおり両方とも閉じていることを独立に確認したが、GitHub 上は 2 件とも `resolved: false`（うち 1 件は `outdated`）で、閉鎖の根拠がスレッドに残っていない。本監査は自分が立てた PR 以外にコメントしないため、報告に留める。 |

## 観察事項（所見には計上しない）

- **INDETERMINATE と NO-GO の区別**：入れ子コンテナの型違反は終了 2（INDETERMINATE）、意味的に誤った
  真偽値は終了 1（NO-GO）に分かれる。どちらも fail-closed で経路を承認しないため欠陥ではないが、
  終了コードを読む側が 2 を「指摘なし」と解釈しないよう記録しておく。
- **否定試験の層**：経路矛盾（片側切替・適格なのに後退）の否定試験は、開発側スイートでは
  `evaluate_p2(...)` / `evaluate_p11(...)` のモジュール API 経由で行われており、CLI 境界を通る
  `CLI-01`〜`CLI-25` の一覧には含まれない。本監査の行列は両集約器の CLI 境界でこれを覆っている。
- **製品側スイートの実測値**：`backend/tests` は監査対象 HEAD で **161 passed（終了 0、8 分 22 秒）**。
  引き継ぎはこの数値を申告していないため対照はしていないが、製品コード無改変と CI の緑を別経路から
  裏づける。
- **本監査自身の計測不具合**：スイート計測探針の初版は `pytest -q` を自前で付けており、
  `backend/pyproject.toml` の `addopts = "-q"` と合わさって `-qq` となり、pytest の集計行が
  出力されなくなっていた（件数 0 を「緑」と記録しかけた）。探針を修正し、集計行が出ない場合は
  `tally_not_printed` として記録するようにしたうえで再計測している。

## 監査自身の健全性

- 集約器 `summarize_p25.py` は **fail-closed**。証拠ファイルの欠落・不正 JSON・型違反・例外送出は
  すべてゲートの不合格として扱う。所見は先に宣言し、**両方向**で突き合わせる（不合格なのに所見が
  ないゲートも、所見があるのに全ゲートが合格したものも NO-GO）。
- 否定試験 **56 件すべて合格**。証拠の欠落・破損・空ディレクトリ、偽の合格ラベル、広がった承認範囲、
  水増しされた件数、重複ゲート ID、未知のゲートを指す所見、未知の深刻度、例外を投げるゲートを
  いずれも拒否することを確認。
- 集約器自身の**変異試験 45 件／45 件検出**（生き残り 0・アンカー不一致 0）。各ゲートを 1 箇所だけ
  弱めた変異体を作り、否定試験が気づくかを測った。初回は **14 件が生き残った**ため、生き残りを
  1 件ずつ潰す試験を追加している（生き残りは「一覧には載っているが実際には検査していないゲート」を
  意味するため）。あわせて、否定試験が 2 つのゲートについて「集約器が探針の要約フラグを信用して
  いて、生データからは導いていない」ことを露わにしたため、保護経路と承認範囲の 2 ゲートを
  生データから再導出するよう書き直している。
- 本監査が追加したファイルは Ruff でも指摘 0 件（`ruff check audit/independent-control-p25`）。

## 禁止事項の遵守

製品コードの修正・既存試験の削除や緩和・NSAD 本体・NSAD-Control 製品部・固定 wheel の変更は
いずれも行っていません。既存監査証拠（`docs/qa/independent-control-p1-1/`・
`docs/qa/independent-control-p2/`・`docs/qa/control-p3-1/`）には触れず、型強制の検査は使い捨てコピー上で
実施しました。`main` へのマージは行っておらず、PR の承認・マージ操作も一切していません。
`main` との統合確認はローカルの一時コミットによるプレビューで、push していません。
