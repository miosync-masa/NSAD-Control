# 独立差分閉鎖監査 — NSAD-Control PR #25（F04 / F05）

PR #25 の F04・F05 修正に対する、黒子（独立監査）側の検査資産一式です。製品コード・既存監査証拠・
固定 wheel・正式タグには一切手を触れていません。追加したのは本ディレクトリと
`docs/qa/independent-control-p25/` だけです。

## 監査対象

| 項目 | 値 |
| --- | --- |
| リポジトリ | `miosync-masa/NSAD-Control` |
| PR | #25 `fix/audit-summarizers-and-cli-contracts` → `main` |
| 監査対象 HEAD | `0e8dfb0a7036132ce2de616e4b0a3bd29be99e24` |
| F04/F05 修正コミット | `99443eadf1e8f838bd511aac977fab60c7d34841` |
| 修正前（差分基準） | `7aa429ad90e66ce0a789b996139ecc693d3116b2` |
| マージベース | `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71` |
| 統合確認に用いた `main` | `7ce2dfb58adc5981b53619c812fe867c3b006e3d`（正式タグ `control-p3.1-stage2`） |
| 固定 wheel | `lambda3_detector-0.1.1-py3-none-any.whl` / SHA-256 `df8f26b1…5784a0` |

監査ホストは **Intel(R) Xeon(R) Processor @ 2.10GHz・`nproc` 1・glibc 2.39** で、Optimized 経路には
**非適格**です。したがって本監査は Standard フォールバック環境での確認であり、開発側が報告した
「実 Optimized 選択環境 134/134」は再現していません（所見 P25-02、保留）。

## 環境の再構築

```bash
python3.13 -m venv VENV
VENV/bin/pip install --require-hashes -r HEAD_REPO/backend/requirements.lock
VENV/bin/pip install --require-hashes -r HEAD_REPO/backend/requirements-dev.lock
VENV/bin/pip install --no-deps HEAD_REPO/vendor/nsad/lambda3_detector-0.1.1-py3-none-any.whl
```

wheel は `python scripts/build_nsad_wheel.py` が固定コミットから再生成します。`vendor/` は
git 管理外のため、作業ツリーを汚さずに配置できます。`--find-links` ではなく wheel の絶対パスを
直接渡してください（前者では PEP 610 の `direct_url.json` が書かれず、固定 wheel の検証が通りません）。

実行時の環境変数は次のとおりです。

```bash
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH="HEAD_REPO/backend"
```

## 探針の引数

**引数の順序はここに書いたとおりです。** いずれの探針も作業ディレクトリに依存せず、対象リポジトリは
引数で受け取ります（内部で `cwd` を切り替えて実 CLI を起動します）。`WORK` は毎回作り直される
一時ディレクトリで、`OUT.json` が機械可読の証跡です。

```bash
# F04/F05：経路 × 適格性の全行列を両集約器の実 CLI に流す（14 ケース × 2 = 28 試行）
python probe_routes_matrix.py HEAD_REPO PYTHON WORK OUT.json

# Codex P2：入れ子コンテナ内の型強制（{"core": 1} が true を満たすか）
python probe_nested_types.py HEAD_REPO PYTHON WORK OUT.json

# 既存証拠に対する判定の非回帰（修正前リポジトリ → 修正後リポジトリ）
python probe_cli_nonregression.py BEFORE_REPO AFTER_REPO PYTHON WORK OUT.json

# 報告された各スイートを実際に回して pytest の集計行を記録する
python probe_suites_p25.py PYTHON OUT.json BASE_REPO HEAD_REPO MERGE_REPO

# main との三者マージ・Stage 2 証拠マニフェスト・静的検査の同一性
python probe_integration.py GIT_DIR MAIN_SHA HEAD_SHA MERGE_REPO RUFF BASE_WT FIX_WT HEAD_WT OUT.json

# 触れてはならない経路に触れていないか（git の差分そのものに問う）
python probe_protected_paths.py GIT_DIR MERGE_BASE HEAD_SHA MAIN_SHA TAG OUT.json

# 「既存35ケース」の件数が台帳から追跡できるか
python probe_case_inventory.py BASE_REPO HEAD_REPO OUT.json
```

`PYTHON` は上で作った venv の `bin/python`、`RUFF` は同じ venv の `bin/ruff` です。
`BASE_WT` / `FIX_WT` / `HEAD_WT` はそれぞれ `7aa429a` / `99443ea` / `0e8dfb0a` の worktree、
`MERGE_REPO` は `main` と HEAD の一時統合ツリーの worktree です（下記）。

一時統合ツリーは次のように作ります。ローカル限定で、push はしていません。

```bash
MT=$(git merge-tree --write-tree MAIN_SHA HEAD_SHA)
IC=$(git commit-tree "$MT" -p MAIN_SHA -p HEAD_SHA -m "local integration preview")
git worktree add --detach MERGE_REPO "$IC"
cp HEAD_REPO/vendor/nsad/*.whl MERGE_REPO/vendor/nsad/
```

## 集約と自己検証

```bash
# 証跡から判定を出す（終了コード 0=GO / 1=NO-GO / 3=CONDITIONAL GO）
python summarize_p25.py RAW_DIR OUT.json

# 集約器の否定試験（証拠の欠落・破損・偽の合格ラベル・自己矛盾する台帳を拒否するか）
P25_RAW=RAW_DIR python -m pytest -q test_summarize_p25.py

# 集約器自身の変異試験（各ゲートを 1 箇所だけ弱めて、否定試験が気づくか）
python mutate_p25.py PYTHON summarize_p25.py test_summarize_p25.py RAW_DIR WORK OUT.json
```

`summarize_p25.py` は **fail-closed** です。証拠ファイルの欠落・不正な JSON・型違反はいずれも
例外ではなくゲートの不合格として扱われ、測っていないものが合格として読まれることはありません。
所見は先に宣言し、両方向で突き合わせます。すなわち「不合格なのに所見がないゲート」も
「所見があるのに全ゲートが合格したもの」も、それ自体を NO-GO とします。

## 判定

`docs/qa/independent-control-p25/report.md` と同 `evidence.json` を参照してください。
