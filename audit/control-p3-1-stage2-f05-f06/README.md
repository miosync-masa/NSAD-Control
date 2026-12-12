# Control-P3.1 Stage 2 — F05/F06 独立閉鎖監査ハーネス・再現手順（`dadbbd0`）

本ディレクトリには、`miosync-masa/NSAD-Control` の Control-P3.1 Stage 2 F05/F06 修正提出（Draft PR #24, 監査対象 HEAD `dadbbd05fa25ed12c2b0c5e7d615185c695f29de`, 前回監査対象 `aa53c505c4c86dbde49af10c3750b16989845c45`, 初回 Stage 2 HEAD `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`, 基準 `main` `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71`）に対する独立閉鎖監査プローブ・動的判定集計器・自己検証試験を格納する。

過去の独立監査ハーネス・自己検証試験（PR #26 50 件 + PR #27 61 件 = 111 件）および過去の全生証拠は **1 バイトも変更・削除せずそのまま保全** している。

すべての再現コマンドは各スクリプトの `argparse` パーサ契約と自動テスト（`test_f05_f06_summarizer.py`）で照合済みである。

## 前提準備（実 ext4 作業領域・比較用 worktree・Alibaba m_384 配備）

```bash
export WORK_EXT4=/var/lib/disk-mounts/audit-p31-s2-f05-f06
export CATALOG_DIR=/var/lib/disk-mounts/audit-p31-s2-f05-f06/catalog
export PRE_AA53_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-pre-aa53c50
export PRE_8F58_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-pre-8f5822c
export P2_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-p2-cf7c224

git worktree add --detach "$PRE_AA53_WORKTREE" aa53c505c4c86dbde49af10c3750b16989845c45
git worktree add --detach "$PRE_8F58_WORKTREE" 8f5822ce6df86767fb192b0f2ef6ec7a537f85aa
git worktree add --detach "$P2_WORKTREE" cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71
```

## 1. 凍結境界・固定 wheel 84 ファイル・PR #26/#27 反例 SHA-256・4 枠/30 秒維持・全試験検証

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_static_f05_f06.py \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/static_and_tests.json
```

## 2. PR #26 未変更プローブ（A01〜A06）の修正後 `dadbbd0` 上での再実行（実 ext4 + 実カーネル tmpfs）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/a01 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/a01_canonical_and_index.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a02_durability_and_ownership.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/a02 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/a02_durability_and_ownership.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a03_generations_and_transitions.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/a03 \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-p2-cf7c224 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/a03_generations_and_transitions.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a04_wheel_equivalence.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-f05-f06/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/a04 \
  --replay-id replay-m_384-longest \
  --route Standard \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/a04_wheel_equivalence.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a05_memory_and_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-f05-f06/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/a05 \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-p2-cf7c224 \
  --replay-id replay-m_384-longest \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/a05_memory_and_perf.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a06_concurrency_and_leaks.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/a06 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/a06_concurrency_and_leaks.json
```

## 3. PR #27 未変更プローブによる F01〜F04 閉鎖維持確認（実 ext4 + 実カーネル tmpfs）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_f01_f04.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/closure_f01_f04 \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-pre-8f5822c \
  --after-raw-dir docs/qa/independent-control-p3-1-stage2-f05-f06/raw \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_f01_f04.json
```

## 4. F05 Admission・Projection 停止管理の独立閉鎖・敵対的境界監査（`aa53c50` 対 `dadbbd0`）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_f05_admission_and_projection.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/closure_f05 \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-pre-aa53c50 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_f05_admission_projection.json
```

## 5. F06 共有 SQLite・時計共通 RLock 契約・128 件ページ照合・auto SQL 不発行監査

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_f06_lock_contract.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/closure_f06 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_f06_lock_contract.json
```

## 6. A06 非同期 teardown 競合再確認・実 Optimized 2/3 報告照合・同期バリア検証

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_a06_recheck.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/closure_a06_recheck \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-pre-aa53c50 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_a06_recheck.json
```

## 7. F05/F06 局所性能非回帰測定（`aa53c50` 対 `dadbbd0` 交互 3 走、実 ext4）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_local_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-f05-f06/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f05-f06/tmp/closure_local_perf \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f05-f06/wt-pre-aa53c50 \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/raw/closure_local_perf.json
```

## 8. 厳格証拠集計および終了コード契約（全 40 必須ゲート）

```bash
.venv/bin/python audit/control-p3-1-stage2-f05-f06/summarize.py \
  --raw-dir docs/qa/independent-control-p3-1-stage2-f05-f06/raw \
  --output docs/qa/independent-control-p3-1-stage2-f05-f06/evidence.json \
  --require-route Standard
```

- 終了コード契約：
  - `0`：`GO` または `CONDITIONAL GO`（全必須 40 ゲート合格かつ Critical/Major 指摘 0 件）
  - `1`：`NO-GO`（必須ゲート 1 件以上の失敗または Critical/Major 指摘あり）
  - `2`：`INDETERMINATE`（生証拠欠損・JSON 破損・型不正・未検証の `--require-route Optimized` 指定時）

## 9. 監査器自己検証スイート（既存 111 件 + 新規全 40 ゲート変異・否定・CLI 試験）

```bash
PYTHONPATH=backend .venv/bin/python -m pytest \
  audit/control-p3-1-stage2/test_stage2_summarizer.py \
  audit/control-p3-1-stage2-closure/test_closure_summarizer.py \
  audit/control-p3-1-stage2-f05-f06/test_f05_f06_summarizer.py -q
```
