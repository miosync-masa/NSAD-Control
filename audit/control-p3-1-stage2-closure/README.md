# Control-P3.1 Stage 2 独立閉鎖監査ハーネス・再現手順（`aa53c50` / `480f8e9`）

本ディレクトリには、`miosync-masa/NSAD-Control` の Control-P3.1 Stage 2 修正提出（Draft PR #24, 監査対象 HEAD `aa53c505c4c86dbde49af10c3750b16989845c45`, 製品修正コミット `480f8e9`, 修正前 HEAD `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`, 基準 `main` `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71`）に対する独立閉鎖監査プローブ・動的判定集計器・自己検証試験を格納する。

初回監査（PR #26 `8184c51`）のハーネス・50件自己検証試験（`audit/control-p3-1-stage2/`）および過去の失敗生証拠（`docs/qa/independent-control-p3-1-stage2/`）は **1 バイトも変更・削除せずそのまま保全** している。

すべての再現コマンドは各スクリプトの `argparse` パーサ契約と自動テスト（`test_closure_summarizer.py`）で照合済みである。

## 前提準備（実 ext4 作業領域・比較用 worktree・Alibaba m_384 配備）

```bash
export WORK_EXT4=/var/lib/disk-mounts/audit-p31-s2-closure
export CATALOG_DIR=/var/lib/disk-mounts/audit-p31-s2-closure/catalog
export PRE_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-closure/wt-pre-8f5822c
export P2_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-closure/wt-p2-cf7c224
export CLOSURE_RAW=docs/qa/independent-control-p3-1-stage2-closure/raw

git worktree add --detach "$PRE_WORKTREE" 8f5822ce6df86767fb192b0f2ef6ec7a537f85aa
git worktree add --detach "$P2_WORKTREE" cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71
```

## 1. 凍結境界・固定 wheel 84 ファイル・PR #26 反例無改変 SHA-256・全試験の検証

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_static_closure.py \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/static_and_tests.json
```

## 2. PR #26 未変更プローブ（A01〜A06）の修正後 `aa53c50` 上での再実行（必須 29 ゲート）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/a01_after \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/a01_canonical_and_index.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a02_durability_and_ownership.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/a02_after \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/a02_durability_and_ownership.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a03_generations_and_transitions.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/a03_after \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-closure/wt-p2-cf7c224 \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/a03_generations_and_transitions.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a04_wheel_equivalence.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-closure/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/a04_after \
  --replay-id replay-m_384-longest \
  --route Standard \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/a04_wheel_equivalence.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a05_memory_and_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-closure/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/a05_after \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-closure/wt-p2-cf7c224 \
  --replay-id replay-m_384-longest \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/a05_memory_and_perf.json

PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a06_concurrency_and_leaks.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/a06_after \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/a06_concurrency_and_leaks.json
```

## 3. F01〜F04 修正前後対照および根本原因・敵対的閉鎖マトリクス（実 ext4 + 実カーネル tmpfs）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_f01_f04.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/closure_f01_f04 \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-closure/wt-pre-8f5822c \
  --after-raw-dir docs/qa/independent-control-p3-1-stage2-closure/raw \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/closure_f01_f04.json
```

## 4. A06 高負荷並走時の非決定的失敗に対する独立計測・同期バリア切り分け調査

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_a06_investigation.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/closure_a06_inv \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-closure/wt-pre-8f5822c \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/closure_a06_investigation.json
```

## 5. F02 HMAC 追加に伴う時計索引容量・単発照会・通常処理・保存コスト局所性能測定（交互 3 走）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2-closure/probe_closure_hmac_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-closure/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-closure/tmp/closure_hmac_perf \
  --pre-worktree /var/lib/disk-mounts/audit-p31-s2-closure/wt-pre-8f5822c \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2-closure/raw/closure_hmac_perf.json
```

## 6. 閉鎖監査 厳格証拠集計および終了コード契約（全 36 必須ゲート）

```bash
.venv/bin/python audit/control-p3-1-stage2-closure/summarize.py \
  --raw-dir docs/qa/independent-control-p3-1-stage2-closure/raw \
  --output docs/qa/independent-control-p3-1-stage2-closure/evidence.json \
  --require-route Standard
```

- 終了コード契約：
  - `0`：`GO` または `CONDITIONAL GO`（全必須 36 ゲート合格かつ Critical/Major 指摘 0 件）
  - `1`：`NO-GO`（必須ゲート 1 件以上の失敗または Critical/Major 指摘あり）
  - `2`：`INDETERMINATE`（生証拠欠損・JSON 破損・型不正・未検証の `--require-route Optimized` 指定時）

## 7. 監査器自己検証スイート（PR #26 既存 50 件 + 閉鎖監査全 36 ゲート変異・否定・CLI 試験）

```bash
PYTHONPATH=backend .venv/bin/python -m pytest \
  audit/control-p3-1-stage2/test_stage2_summarizer.py \
  audit/control-p3-1-stage2-closure/test_closure_summarizer.py -q
```
