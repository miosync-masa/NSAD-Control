# Control-P3.1 Stage 2 独立受入監査ハーネス・再現手順

本ディレクトリには、`miosync-masa/NSAD-Control` の Control-P3.1 Stage 2（Draft PR #24, HEAD `8f5822ce6df86767fb192b0f2ef6ec7a537f85aa`, 基準 `main` `cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71`）に対する独立受入監査プローブおよび厳格判定集計器を格納する。

すべての再現コマンドは各スクリプトの `argparse` パーサ契約と自動テスト（`test_stage2_summarizer.py`）で照合済みである。

## 前提準備（実 ext4 作業領域・Alibaba m_384 配備・P2 比較用 worktree）

```bash
export WORK_EXT4=/var/lib/disk-mounts/audit-p31-s2-work
export CATALOG_DIR=/var/lib/disk-mounts/audit-p31-s2-work/catalog
export P2_WORKTREE=/var/lib/disk-mounts/audit-p31-s2-work/wt-p2-main
export RAW_DIR=docs/qa/independent-control-p3-1-stage2/raw

git worktree add --detach "$P2_WORKTREE" cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71
```

`CATALOG_DIR` には Control-P2 承認済み手順で抽出した `replay-m_384-longest` を配備する。

## 1. 凍結境界・固定 wheel 来歴・既存全試験の検証

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_static_and_tests.py \
  --output docs/qa/independent-control-p3-1-stage2/raw/static_and_tests.json
```

## 2. CP3-S2-A01：正本分割 JSONL・封印付き HEAD・派生 SQLite 索引監査

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a01 \
  --output docs/qa/independent-control-p3-1-stage2/raw/a01_canonical_and_index.json
```

## 3. CP3-S2-A02：耐久性・所有権・実 ext4 / 実カーネル ENOSPC 障害注入監査

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a02_durability_and_ownership.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a02 \
  --output docs/qa/independent-control-p3-1-stage2/raw/a02_durability_and_ownership.json
```

## 4. CP3-S2-A03：世代・巻戻し・P2 main 等価性・Stage 3 引継ぎ監査

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a03_generations_and_transitions.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a03 \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-work/wt-p2-main \
  --output docs/qa/independent-control-p3-1-stage2/raw/a03_generations_and_transitions.json
```

## 5. CP3-S2-A04：固定 wheel 独立逐次オラクル（全 34,334 正本レコード + 行 17,166 別プロセス冷間復元）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a04_wheel_equivalence.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-work/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a04 \
  --replay-id replay-m_384-longest \
  --route Standard \
  --output docs/qa/independent-control-p3-1-stage2/raw/a04_wheel_equivalence.json
```

## 6. CP3-S2-A05：有界メモリ・性能比較（P2 main 対 Stage 2 交互 3 走・WS MAX 分離・複数規模・I-19）

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a05_memory_and_perf.py \
  --catalog /var/lib/disk-mounts/audit-p31-s2-work/catalog \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a05 \
  --p2-worktree /var/lib/disk-mounts/audit-p31-s2-work/wt-p2-main \
  --replay-id replay-m_384-longest \
  --trials 3 \
  --output docs/qa/independent-control-p3-1-stage2/raw/a05_memory_and_perf.json
```

## 7. CP3-S2-A06：並行読出し 4 枠上限・世代 pin・実 TCP 切断・資源解放監査

```bash
PYTHONPATH=backend .venv/bin/python audit/control-p3-1-stage2/probe_a06_concurrency_and_leaks.py \
  --work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a06 \
  --output docs/qa/independent-control-p3-1-stage2/raw/a06_concurrency_and_leaks.json
```

## 8. 厳格証拠集計および終了コード契約（`summarize.py`）

```bash
.venv/bin/python audit/control-p3-1-stage2/summarize.py \
  --raw-dir docs/qa/independent-control-p3-1-stage2/raw \
  --output docs/qa/independent-control-p3-1-stage2/evidence.json \
  --require-route Standard
```

- 終了コード契約：
  - `0`：`GO` または `CONDITIONAL GO`（全必須 29 ゲート合格かつ Critical/Major 指摘 0 件）
  - `1`：`NO-GO`（必須ゲート 1 件以上の失敗または Critical/Major 指摘あり — `8f5822c` 実測証拠では `CP3-S2-F01..F03` により `NO-GO` / 終了コード `1` を返す）
  - `2`：`INDETERMINATE`（生証拠ファイルの欠損・JSON 破損・型不正・必須経路未実施、例：`--require-route Optimized` を実 Optimized 非適格ホストで指定した場合）

## 9. 監査器自身の変異試験・否定試験・CLI パーサ契約試験

```bash
PYTHONPATH=backend .venv/bin/python -m pytest audit/control-p3-1-stage2/test_stage2_summarizer.py -q
```
