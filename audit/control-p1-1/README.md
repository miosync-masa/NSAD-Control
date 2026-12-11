# Control-P1.1（PR #20 `de811a4`）独立差分監査の再実行手順

監査対象はドラフト PR #20 `de811a4192c8b9db0f8009186dd2221f33f10d3f`（製品コミット `e4e64bb4752ee5a524336312ff00f2ede8c18c32`）、差分基準は `main` `6bd3a3f52739d72f617eeafafa5f40465130935c` である。監査結果は [`docs/qa/independent-control-p1-1/report.md`](../../docs/qa/independent-control-p1-1/report.md) および [`docs/qa/independent-control-p1-1/evidence.json`](../../docs/qa/independent-control-p1-1/evidence.json) を参照する。

本ディレクトリの [`probe_p11_independent.py`](probe_p11_independent.py) は製品コードを一切 `import` せず、すべてのバックエンドを [`audit/control-p1-d33/faultsrv.py`](../control-p1-d33/faultsrv.py) 経由の独立 OS プロセスとして起動する。これにより、ディレクトリ inode 上の `flock` 排他、`SIGKILL`、システムコール境界での `EIO`／`ENOSPC` 注入、および旧版（`6bd3a3f`）と候補（`de811a4`）の版間引き継ぎを実プロセス・実 `ext4` 上で検証する。

## 1. 環境準備

```bash
NSAD_CONTROL_DEV=1 scripts/setup.sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NSAD_GATE1_PATH=Standard
PY=.venv/bin/python
# 実 ext4 マウント配下に一時作業領域と差分基準ワークツリーを作成する
EXT4_WORK=$(mktemp -d /var/lib/disk-mounts/audit-p1-1-XXXXXX)
RAW=docs/qa/independent-control-p1-1/raw
mkdir -p "$RAW"
git worktree add --detach "$EXT4_WORK/wt-main" 6bd3a3f52739d72f617eeafafa5f40465130935c
```

## 2. Control-P1.1 独立敵対的プローブ（実 `ext4`）

```bash
$PY audit/control-p1-1/probe_p11_independent.py \
  "$EXT4_WORK/wt-main" \
  "$EXT4_WORK/indep" \
  "$RAW/ext4-independent-p11-Standard.json"
```

検証スイートの構成は以下のとおり。

| スイート | 対象 | 主な検証内容 |
|---|---|---|
| `Suite A`（`A1`〜`A10`） | `D33-A02`／`I-16` | 稼働中の `state/checkpoint-list.json` 削除・7種の破損（0バイト、不正JSON、旧部分集合、幽霊ID、重複ID、パストラバーサル、壊れた symlink）に対する `restore` 先行／`save` 先行双方の無再起動回復、台本保存横断シーク時の回復、非保存シーク・ディレクトリ置換時の観察確認、台帳欠損・破損時の 503 拒否、`repair_checkpoint_view` 中および台帳同期後ビュー置換前の `EIO`／`ENOSPC`／`SIGKILL`＋`STORAGE_LOCKED` 競合者の未確定非表示と差分ゼロ、コールド起動時の破損台帳停止・未封印偽造保存の不採用・鍵欠損停止 |
| `Suite B`（`B1`〜`B5`） | `D33-A03`／`I-17` | 初回発番3段階（準備標識・暫定 `revision.json`・完了標識）の6境界×（`EIO`／`ENOSPC`／`SIGKILL`）全18ケース、暫定記録 `last_rev=5` の単調下限維持、旧形式5像＋半書き準備標識＋symlink標識の全7像フェイルクローズ（`MISSING`・409・差分ゼロ）、完了後の `revision.json` 削除（保存0件）での `MISSING` 停止、準備標識と5種の既存履歴矛盾での `CORRUPTED` 停止（差分ゼロ） |
| `Suite C` | 版間互換性 | `6bd3a3f` プロセスが実 `ext4` 上で作成した手動保存・台本保存・自動保存・封印鍵を、別プロセスの `de811a4` でそのまま起動・一覧表示・双方復元（`rev 1`, `rev 2`）・旧 `rev 0` 操作 409 拒否・WebSocket 先頭再同期・既存保存と封印鍵のバイト無変更・新規保存追記（計3件）まで検証 |

## 3. D-33 無変更プローブによる修正前後比較と電源断モデル（実 `ext4`）

```bash
# D33-A02 修正前後（無変更の probe_view.py）
PYTHONPATH="$EXT4_WORK/wt-main/backend" $PY audit/control-p1-d33/probe_view.py \
  "$EXT4_WORK/view-before" "$RAW/ext4-view-before-6bd3a3f.json"
$PY audit/control-p1-d33/probe_view.py \
  "$EXT4_WORK/view-after" "$RAW/ext4-view-after-de811a4.json"

# D33-A03 修正前後（無変更の crash_model_audit.py）
$PY audit/control-p1-d33/crash_model_audit.py \
  "$EXT4_WORK/wt-main" "$EXT4_WORK/crash-before" "$RAW/ext4-crashmodel-before-6bd3a3f-Standard.json"
$PY audit/control-p1-d33/crash_model_audit.py \
  . "$EXT4_WORK/crash-after" "$RAW/ext4-crashmodel-after-de811a4-Standard.json"

# 開発者プローブの無変更再実行（実 ext4）
$PY scripts/control_p11_probe.py \
  "$EXT4_WORK/dev-p11" "$RAW/ext4-dev-control-p11-Standard.json"
```

## 4. Control-P1・MVP 全体の非回帰（実 `ext4` ＋ カーネル `tmpfs`）

[`audit/control-p1-d33/README.md`](../control-p1-d33/README.md) に記載された D-33 プローブ群（`probe_r01.py`, `probe_r02.py`, `probe_r03.py`, `probe_rootmove.py`）、PR #15〜#17 固定プローブ、開発者障害注入／並行排他ハーネス、状態機械 130 遷移、数値オラクル 7 シナリオ 92,445 比較、実 Chromium 7 シナリオおよび停止画面（`MISSING`・`STORAGE_LOCKED`）、バックエンド 146 試験、フロントエンド 7 試験・本番ビルドを無変更で実行する。

## 5. 機械可読記録の集計と後片付け

```bash
$PY audit/control-p1-1/summarize.py "$RAW" docs/qa/independent-control-p1-1/evidence.json
git worktree remove --force "$EXT4_WORK/wt-main"
rm -rf "$EXT4_WORK"
```

実 `Optimized` 経路は適格 CPU（AMD EPYC 9V74）でのみ成立する。非適格 CPU 上での `Standard` フォールバックは `Optimized` 合格として計上しない。
