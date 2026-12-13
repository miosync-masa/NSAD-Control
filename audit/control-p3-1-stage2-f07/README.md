# Control-P3.1 Stage 2 — F07 独立最終閉鎖監査ハーネス・再現手順（`28d3d31`）

本ディレクトリには、`miosync-masa/NSAD-Control` の Control-P3.1 Stage 2 F07 修正提出（Draft PR #24, 監査対象 HEAD `28d3d31a537633431593d81f0d9868c38f3028fd`, 製品修正コミット `23aba9afc2ad60e1e836622e8aa3ea98aecfeaa7`, 前回監査対象 `dadbbd05fa25ed12c2b0c5e7d615185c695f29de`, 初回閉鎖対象 `aa53c505c4c86dbde49af10c3750b16989845c45`, 初回 Stage 2 HEAD `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`, 基準 `main` `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71`）に対する独立最終閉鎖監査プローブ・全 42 ゲート動的判定集計器・自己検証試験を格納する。

過去の独立監査ハーネス・自己検証試験（PR #26 `50` 件 + PR #27 `61` 件 + PR #28 `69` 件 = `180` 件）および過去の全失敗生証拠は **1 バイトも変更・削除せずそのまま保全** している。

すべての再現コマンドは各スクリプトの `argparse` パーサ契約と自動テスト（`test_f07_summarizer.py`）で照合済みである。

## 前提準備（実 ext4 作業領域・比較用 worktree・Alibaba m_384 配備）

```bash
export WORK_EXT4=/var/lib/disk-mounts/audit-p31-s2-f07
export CATALOG_DIR=/var/lib/disk-mounts/audit-p31-s2-f07/catalog
export PRE_DADBBD0_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-dadbbd0
export PRE_AA53_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-aa53c50
export PRE_8F58_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-8f5822c
export P2_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-f07/wt-p2-cf7c224

git worktree add --detach "$PRE_DADBBD0_WORKTREE" dadbbd05fa25ed12c2b0c5e7d615185c695f29de
git worktree add --detach "$PRE_AA53_WORKTREE" aa53c505c4c86dbde49af10c3750b16989845c45
git worktree add --detach "$PRE_8F58_WORKTREE" 8f5822ce6df86767fb192b0f2ef6ec7a537f85aa
git worktree add --detach "$P2_WORKTREE" cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71
```

## 1. 凍結境界・固定 wheel 84 ファイル・PR #26/#27/#28 全 19 ファイル SHA・4 枠/30 秒維持・全 298 件試験検証

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f07/probe_static_f07.py \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/static_and_tests.json
```

## 2. PR #26 未変更プローブ（A01〜A06）の修正後 `28d3d31` 上での再実行（実 ext4 + 実カーネル tmpfs）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/a01 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/a01_canonical_and_index.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a02_durability_and_ownership.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/a02 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/a02_durability_and_ownership.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a03_generations_and_transitions.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/a03 \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-p2-cf7c224 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/a03_generations_and_transitions.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a04_wheel_equivalence.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-f07/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/a04 \
  --replay-id replay-m_384-longest \
  --route Standard \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/a04_wheel_equivalence.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a05_memory_and_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-f07/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/a05 \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-p2-cf7c224 \
  --replay-id replay-m_384-longest \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/a05_memory_and_perf.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a06_concurrency_and_leaks.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/a06 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/a06_concurrency_and_leaks.json
```

## 3. PR #27・PR #28 未変更プローブによる F01〜F06 および原 F07 反例の閉鎖確認（実 ext4 + 実カーネル tmpfs）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_f01_f04.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/closure_f01_f04 \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-8f5822c \
  --after-raw-dir docs/qa/independent-control-p3-1-stage2-f07/raw \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/closure_f01_f04.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_f05_admission_and_projection.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/closure_f05 \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-aa53c50 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/closure_f05_admission_projection.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_f06_lock_contract.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/closure_f06 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/closure_f06_lock_contract.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f05-f06/probe_a06_recheck.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/closure_a06_recheck \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-aa53c50 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/closure_a06_recheck.json
```

## 4. F07 独立最終閉鎖監査（`dadbbd0` 対 `28d3d31` 前後対照・7 障害×実 TCP 5 経路/内部 10 経路の独立初回接触・途中移動・復元世代・並行発番）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f07/probe_f07_closure.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/closure_f07 \
  --dadbbd0-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-dadbbd0 \
  --aa53-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-aa53c50 \
  --after-f05-json docs/qa/independent-control-p3-1-stage2-f07/raw/closure_f05_admission_projection.json \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/closure_f07_unpolled_admission.json
```

## 5. F07 局所読出し入場・時計索引性能非回帰測定（`dadbbd0` 対 `28d3d31` 交互 3 走、実 ext4）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-f07/probe_f07_local_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-f07/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-f07/tmp/closure_local_perf \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-f07/wt-pre-dadbbd0 \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2-f07/raw/closure_local_perf.json
```

## 6. 厳格証拠集計および終了コード契約（全 42 必須ゲート）

```bash
.venv/bin/python audit/control-p3-1-stage2-f07/summarize.py \
  --raw-dir docs/qa/independent-control-p3-1-stage2-f07/raw \
  --output docs/qa/independent-control-p3-1-stage2-f07/evidence.json \
  --require-route Standard
```

- 終了コード契約：
  - `0`：`GO` または `CONDITIONAL GO`（全必須 42 ゲート合格かつ Critical/Major 指摘 0 件）
  - `1`：`NO-GO`（必須ゲート 1 件以上の失敗または Critical/Major 指摘あり）
  - `2`：`INDETERMINATE`（生証拠欠損・JSON 破損・型不正・未検証の `--require-route Optimized` 指定時）

## 7. 監査器自己検証スイート（既存 180 件 + 新規全 42 ゲート変異・否定・CLI 試験）

```bash
PYTHONPATH=backend .venv/bin/python -m pytest \
  audit/control-p3-1-stage2/test_stage2_summarizer.py \
  audit/control-p3-1-stage2-closure/test_closure_summarizer.py \
  audit/control-p3-1-stage2-f05-f06/test_f05_f06_summarizer.py \
  audit/control-p3-1-stage2-f07/test_f07_summarizer.py -q
```
