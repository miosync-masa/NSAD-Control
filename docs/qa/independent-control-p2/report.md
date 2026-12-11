# Control-P2 独立受入監査報告書 — 実データ統合および運用リプレイ（PR #22 `d758fc5`）

**総合判定：GO**（受入対象：**単一設備のローカル記録実データ再生**。独立実行範囲：`Standard` 演算経路・実 `ext4` `/dev/vda`・Linux mount namespace 上の実カーネル `tmpfs` `ENOSPC`。実 `Optimized` 経路は本監査ホスト CPU が非適格のため**未実行**であり、`Standard` フォールバックは合格として計上しない。通常速度 `1x` での 4 日間実時間連続稼働および物理電源断は**未検証**。）

| 項目 | 内容 |
|---|---|
| 監査対象 | [ドラフト PR #22](https://github.com/miosync-masa/NSAD-Control/pull/22) ブランチ `feat/control-p2-operational-replay` HEAD `d758fc52aa07e136dc3edb52fc7281e8ea87be77` |
| 差分基準 | Control-P1.1 承認後の `main` `360c90e392100b2cf5ddd21eaf13005c3aed9304` |
| 実装担当 ／ 独立監査担当 | Codex（実装） ／ Carbon（独立受入監査） |
| 監査環境 | Linux 6.18.65、Intel(R) Xeon(R) CPU @ 2.30GHz（2 vCPU；実 `Optimized` 非適格）、Python 3.13.18（NumPy 2.5.5, SciPy 1.18.1, scikit-learn 1.9.1, Numba 0.68.1）、Node.js v22.23.5、Chromium（Headless Chrome for Testing `159.0.8154.6`）、実 `ext4`（`/dev/vda` → `/var/lib/disk-mounts`）、Linux mount namespace `tmpfs`（`unshare -Ur -m`） |
| NSAD 凍結資産 | ソースコミット `cc892877e63a3080b7bddf575c0b965f155cbbb3`（凍結タグ `v5.2.3` `e00697c0b26bf0e66d32d7fd9341b113a2f557b3`）、固定 wheel `vendor/nsad/lambda3_detector-0.1.1-py3-none-any.whl` SHA-256 `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（インストール済み RECORD 全 84 ファイル一致検証済） |
| 新規所見集計 | **Critical：0 件 ／ Major：0 件 ／ Minor：1 件（`CP2-MIN-01`） ／ 観察事項：4 件（`CP2-OBS-01`〜`04`）** |

[機械可読記録 (`evidence.json`)](evidence.json) · [独立監査スイート・再実行手順 (`audit/control-p2/README.md`)](../../../audit/control-p2/README.md) · [生出力 JSON (`raw/`)](raw/) · [実 Chromium 画面証跡 (`screenshots/`)](screenshots/)

> [!IMPORTANT]
> **本受入判定（GO）の適用範囲と除外事項**
> 本監査の GO 判定は、**記録済みの単一設備実データ（Alibaba Cluster Trace v2018 `m_384`）をローカル配備カタログから読み込み、固定 NSAD エンジン（Core および Phase 2）で観測・診断・保存・別プロセス復元・管制画面公開を行うローカル運用リプレイ機能**に厳密に限定される。以下の項目は本監査の GO の主張に**一切含めない**。
> 1. 実設備での故障検出性能
> 2. 誤警報率
> 3. 参照設備（`m_384`）の真の健全性
> 4. 複数設備の常時監視性能
> 5. 実設備へのオンライン接続
> 6. 物理電源断耐久性
> 7. Control-P3 の本番配備保証

---

## 1. 差分境界・凍結資産・実行時依存の監査

差分基準 `360c90e392100b2cf5ddd21eaf13005c3aed9304` から対象 HEAD `d758fc52aa07e136dc3edb52fc7281e8ea87be77` までの全変更ファイルを検査し、凍結資産および既存保証境界の不変性を確認した。

| 監査区分 | 独立確認結果 |
|---|---|
| 固定 NSAD wheel・由来検証 | `vendor/nsad/lambda3_detector-0.1.1-py3-none-any.whl` の SHA-256 は `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0` で不変。[`require_verified_provenance()`](../../../backend/nsad_control/provenance.py) によりインストール済み 84 ファイル中 0 件の不一致・0 件の欠損を確認。 |
| 凍結モジュール（`0 diff`） | `deploy/*`、`backend/pyproject.toml`、`backend/requirements*.lock`、[`observer.py`](../../../backend/nsad_control/observer.py)、[`scenarios.py`](../../../backend/nsad_control/scenarios.py)、[`synthetic.py`](../../../backend/nsad_control/synthetic.py)、[`persistence.py`](../../../backend/nsad_control/persistence.py)、[`checkpoints.py`](../../../backend/nsad_control/checkpoints.py)、[`provenance.py`](../../../backend/nsad_control/provenance.py)、既存バックエンド試験 10 ファイル、`frontend/tests/*`、既存監査資産（`audit/*`, `docs/qa/independent-*`）、[`docs/state_transition_model.md`](../../state_transition_model.md)（`I-1`〜`I-17`）、[`docs/api_contract.md`](../../api_contract.md) すべて **差分 0 行**。 |
| 研究用実験コードの非混入 | `backend/nsad_control/*` の全 `import` を走査し、NSAD 研究用実験ハーネス（`experiments/`, `alibaba_adapter.py`, `causal_schema.py`, `tests/` 等）への実行時依存が **0 件**であり、固定 wheel の公開 API（`lambda3_detector.model_builder`, `lambda3_detector.preprocessing`, `lambda3_detector.gate2`, `context_conditioned_nsad.engine`）のみを使用していることを確認。 |
| Control-P2 製品変更範囲 | バックエンドは新規 [`replay.py`](../../../backend/nsad_control/replay.py) と [`session.py`](../../../backend/nsad_control/session.py)・[`runner.py`](../../../backend/nsad_control/runner.py)・[`app.py`](../../../backend/nsad_control/app.py) のカタログ統合のみ。フロントエンドは記録実データ由来表示・秒単位原データ時刻表示・反事実タグバッジ・模擬途絶表記の拡張のみ。 |

---

## 2. `QA-A`：Alibaba Cluster Trace v2018 原本からの独立再構成

Control 側の変換スクリプト [`scripts/alibaba_v2018.py`](../../../scripts/alibaba_v2018.py) をオラクルとして使用せず、配布元の原アーカイブおよび研究仕様から独立 C99 スキャナ（[`scan_parent_batch_instance.c`](../../../audit/control-p2/scan_parent_batch_instance.c)）と独立 Python 検証器（[`independent_alibaba_audit.py`](../../../audit/control-p2/independent_alibaba_audit.py)）を用いて `Raw-5D`／`Rate-5D` を再構成した（証跡：[`qa_a1_parent_batch_instance.json`](raw/qa_a1_parent_batch_instance.json), [`qa_abcde_independent_alibaba.json`](raw/qa_abcde_independent_alibaba.json)）。

### 2.1 `A1`：親 `batch_instance.tar.gz` を含む全原本と `m_384` 抽出の完全性

開発者（Codex）環境では公式 OSS エンドポイントへのアクセス制限（HTTP 403）によりオペレーター提供の設備抽出ファイルを受領していたため、本監査では公式配布元の**親 `batch_instance.tar.gz`（21.2 GB）を直接取得し、全 13.5 億行を独立走査**して完全性を検証した。

| 対象アーカイブ | 検証サイズ（Bytes） | 実測 SHA-256（公式 v2018 固定値と照合） | 独立走査結果 |
|---|---:|---|---|
| `batch_instance.tar.gz`（親原本） | `21,204,654,955` | `e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6`（**一致**） | 展開後 `111,339,337,441` B、全 **`1,351,255,775` 行**走査（不正行 `0`）。`m_384` 該当 **`352,562` 行**（元 CSV 1 始まり行番号 `1,265`〜`1,351,253,004` 厳密単調増加、他設備混入 `0`、欠落・重複 `0`）。 |
| `machine_usage.tar.gz` | `1,774,523,160` | `3e6ee87fd204bb85b9e234c5c75a5096580fdabc8f085b224033080090753a7a`（**一致**） | 全 `236,403,927` 行走査、`m_384` 該当 **`60,539` 行**（元アーカイブ内の時刻順序逆転 `8` 箇所、重複時刻 `0`、時刻範囲 `0`〜`691,190` 秒）。 |
| `batch_task.tar.gz` | `130,310,549` | `7c4b32361bd1ec2083647a8f52a6854a03bc125ca5c202652316c499fbf978c6`（**一致**） | 計画 CPU 結合キー `(job_name, task_name)` 抽出・完全照合。 |
| `machine_meta.tar.gz` / `container_meta.tar.gz` | `92,432` / `2,491,220` | `b5b1b786...` / `febd75e6...`（**一致**） | Stage 0 記録値と完全一致。 |

- **圧縮表現差と展開データ内容一致の分離確認**：親 `batch_instance.tar.gz` から抽出した `m_384` 全 `352,562` 行の生 14 列 CSV（`28,833,065` B）の SHA-256 は `fb36b0de4f89036395c7bb238f1a7c2288f7d069aa06327884cf2d3981f32252` であり、NSAD Stage 0 研究時の原本抽出 `cohort_batch_instance.csv` 内の `m_384` レコード群と **1 バイトの差もなく一致**した。さらに元行番号を先頭列に付与した 15 列 CSV（`32,422,348` B、SHA-256 `654d7004...`）を Python `GzipFile(compresslevel=6, mtime=0)` で圧縮したサイズは **`9,478,482` B** となり、Codex 受領ファイルの圧縮サイズ（`9,478,482` B）とバイト数まで一致した（gzip ヘッダーの `mtime`/OS メタデータのみが異なる圧縮表現差であり、変換後の正規化 `m_384.csv` SHA-256 `b6428aa52594b410ceee30f5b724d3fbda9c7e7baf0f64e7c59e9df6c4545019` は完全一致）。

### 2.2 `A2`・`A3`：独立前処理（`Raw-5D` → `Rate-5D`）と期待値の完全再現

- **特徴量順序・単位・因果レート変換**：`("cpu_util_percent", "mem_util_percent", "net_in", "net_out", "disk_io_percent")` の順序、瞬時値 3 系統（`%`、`[0, 100]` 範囲外および負値番兵 `-1` → `NaN`）と積算カウンタ 2 系統（`net_in`, `net_out`：`normalized` → `CausalRateTransformer(expected_sampling_interval=10.0, comm_loss_gap_multiplier=3.5, rate_time_unit=10.0)` による `normalized/10s` への因果差分変換）を確認した。
- **架空フレーム非挿入と単フレーム／チャンク等価性**：元データにない時刻の補間や正常値埋めは **0 行**であり、各区間の先頭行（冷間開始 1 行）および `> 35` 秒ギャップ直後の復旧行ではカウンタ差分を定義できないため `NaN`（`UNOBSERVABLE_MISSING_VALUE`）となり、同時に `COMM_LOSS_GAP` イベントが記録される。単フレーム逐次処理と一括チャンク処理の出力はビット完全一致した。

| 項目 | 開発者報告 | 独立再構成の実測値 | 内訳・検証結果 |
|---|---:|---:|---|
| `m_384` 原観測行 | 60,539 | **60,539** | 時刻 `0`〜`691,190` 秒、重複時刻 `0`、カウンタリセット `0` |
| 参照期間 `[0, 259200)` の入力行 | 17,593 | **17,593** | 時刻 `0`〜`259,190` 秒 |
| 参照期間 `[0, 259200)` の有効行 | 17,558 | **17,558** | 観測不能 `35` 行 ＝ 先頭冷間開始 `1` 行 ＋ `>35s` ギャップ復旧 `34` 行 |
| 緩衝期間 `[259200, 345600)` の入力行 | （8,613） | **8,613** | 参照にも評価にも不使用（合計 `17,593 + 8,613 + 34,333 = 60,539`） |
| 評価期間 `[345600, 691200)` の入力行 | 34,333 | **34,333** | 時刻 `345,600`〜`691,190` 秒 |
| 評価期間の観測不能行 | 37 | **37** | 先頭冷間開始 `1` 行 ＋ `disk_io_percent = -1` 範囲外 `12` 行 ＋ `>35s` ギャップ復旧 `24` 行 |
| 評価期間の通信ギャップ | 24 イベント | **24 イベント** | 前処理器・Core・Phase 2 の各層で同一 24 箇所の `COMM_LOSS_GAP` |

---

## 3. `QA-B`：参照構築と時系列分離の独立検証

### 3.1 `B1`〜`B3`：34 連続有効区間の構造・`FIRST_CONTIGUOUS`・`LONGEST_CONTIGUOUS`

参照期間 `[0, 259200)` の前処理後有効行 `17,558` 行を観測不能境界（35 行）で分割し、固定 wheel の `fit_frozen_reference` で全区間を独立評価した。

| 検証項目 | 期待値 | 独立検証結果 | 詳細 |
|---|---:|---:|---|
| 連続有効区間総数（`B1`） | 34 本 | **34 本** | 有効行合計 `17,558` 行 |
| `120` 行以上の区間（`B1`） | 21 本 | **21 本** | 固定 wheel の `min_train_rows=120` を満たす候補 |
| Core 参照充足区間（`B1`） | 9 本 | **9 本** | 第 `3, 12, 16, 20, 23, 24, 31, 33, 34` 区間（実効空間診断窓 `>= 30`） |
| `120` 行以上だが `HOLD` となる区間（`B1`） | 12 本 | **12 本** | いずれも実効空間診断窓 `1 < 30`（`SpatialMomentDiagnosis` 最小窓数不足） |
| `FIRST_CONTIGUOUS`（`B2`） | 第 1 区間・185 行 | **第 1 区間・185 行** | 時刻 `10`〜`1,890` 秒、実効窓 `1`（必要 `30`）。評価は **`34,296` 行 `REFERENCE_INSUFFICIENT_HOLD` ＋ `37` 行観測不能** を完全再現 |
| `LONGEST_CONTIGUOUS`（`B3`） | 第 31 区間・5,581 行 | **第 31 区間・5,581 行** | 時刻 `160,600`〜`217,010` 秒（元 ID `machine_usage.csv:71787890`〜`99221558`）、実効診断窓 **`200`**、参照不足 `HOLD` **`0` 行** |

- **規則導入のコミット時系列確認（`B3`）**：Git 履歴より、①初回 `FIRST_CONTIGUOUS` 評価（`c00720a`、`34,296` 行 HOLD）→ ②参照期間 34 区間の構造調査（`11e7980`）→ ③`LONGEST_CONTIGUOUS` 選択規則とタイブレーク規則（有効行数最大・同数時は開始時刻最小）の [`docs/control_p2_design.md`](../../control_p2_design.md) への固定（`a5b599a`）→ ④最長区間での Core 評価実行（`a2b36da`）の順序であることを確認した。すなわち最長区間評価の実行前に規則は固定されているが、初回 `FIRST_CONTIGUOUS` 評価の結果を受けて導入された規則であり、当初からの事前登録とは区別して正確に記録されている。
- **評価データ改変に対する不変性（`B3` 敵対的試験）**：`t >= 259,200` の全観測値を乱数置換・極端値置換・全欠損化した改変ストリームを与えても、選択される第 31 区間、`C5` 校正値、ならびに適合後の Core／Phase 2 複合同一性指紋（`83801c4b...` / `4336a128...`）が **1 ビットも変化しない**ことを確認した。

### 3.2 `B4`：過去研究との参照構築仕様の区別

過去の Alibaba Stage 1〜3 研究では参照期間全体の有限行 `17,558` 行を連結して適合していた（Core 警報 `619` 行）のに対し、現行製品では公開ビルダー契約に従い**単一の連続有効区間（第 31 区間 `5,581` 行）**のみを `fit_frozen_reference`／`fit_context_reference` に渡す（Core 警報 `11,129` 行）。ギャップを跨ぐ暗黙連結を行わない製品仕様が厳格に維持されていることを確認した。

---

## 4. `QA-C`：`C5` 指令相当タグの因果性と支持条件

### 4.1 `C1`・`C2`：原データからの独立タグ再構築と未来情報非混入の敵対的検証

1. **研究実装・原データとの完全一致（`C1`）**：独立実装および NSAD 研究リポジトリの `build_causal_machine_stream` の双方を親原本由来の `m_384` データに適用し、計画 CPU 結合キー **`221,359 / 221,359` 種一致**、参照期間校正値 **`lease = 2,062` 秒・計画 CPU `p50 = 2,275.0`・`p85 = 3,650.0` 完全一致**、および全 **`60,539 / 60,539` 行の `C5` タグ完全一致（不一致 0）**を確認した。また事後確定列（`batch_instance.status`, `total_seq_no`, `cpu_avg/max`, `mem_avg/max`, `batch_task.status`, `batch_task.end_time`）は構造上一切参照されていない。
2. **未来イベント削除・改変による因果性証明（`C2`）**：同時刻境界（`start_time == t == end_time` の 8 箇所を含む）を網羅する 22 箇所の切断時刻 `t_cut` に対し、①`t > t_cut` の全開始イベント削除＋`end_time > t_cut` の全完了時刻の未来延長、および ②`t > t_cut` への超高負荷架空バッチ大量注入＋即座完了改変の **計 44 通りの敵対的未来改変**を実施した結果、全ケースで時刻 `t <= t_cut` のタグ列は **不一致 0（100% 接頭辞不変）**であった。すべての行で `tag_available_at <= timestamp` が成立している。

### 4.2 `C3`：タグ支持数と `HOLD`／欠測の厳密分離

第 31 参照区間（`5,581` 行）におけるタグ支持数（最小支持閾値 `min_context_ref_frames = 200`）と評価区間（`34,333` 行）の挙動は以下のとおり開発者報告と完全一致した。

| `C5` タグ（内部表記） | 参照行数（`5,581` 行中） | 支持判定（`>= 200`） | 評価行数（`34,333` 行中） | Phase 2 での扱い |
|---|---:|---|---:|---|
| 標準負荷 onset（`tier1_std_batch\|onset_0_30s`） | **1,888** | 支持済 | **18,124** | 通常観測（欠測 18 行は `UNOBSERVABLE`） |
| 高負荷 onset（`tier2_high_batch\|onset_0_30s`） | **3,690** | 支持済 | **16,002** | 通常観測（欠測 19 行は `UNOBSERVABLE`） |
| 標準負荷 steady（`tier1_std_batch\|steady_active`） | **3** | **支持不足（`< 200`）** | **194** | 全 194 行 `CONTEXT_UNSEEN_OR_THIN_HOLD` |
| 高負荷 steady（`tier2_high_batch\|steady_active`） | **0** | **未出現（`0`）** | **13** | 全 13 行 `CONTEXT_UNSEEN_OR_THIN_HOLD` |

- 支持不足 194 行＋未知タグ 13 行＝**計 `207` 行すべてが `CONTEXT_UNSEEN_OR_THIN_HOLD`** となり、入力欠測 **`37` 行の `UNOBSERVABLE_MISSING_VALUE`** と混同されず、別タグ参照への流用や無条件 Core モデルへの黙示的フォールバックが一切発生しないこと（`hold_mask == True`, 有効観測指数未加算, 累積台帳凍結保持）を確認した。

---

## 5. `QA-D`：固定 wheel 公開 API による独立数値オラクル

Control の観測・集計コードを一切 `import` せず、固定 wheel の公開 API（`load_reference`, `CausalRateTransformer`, `NSADStreamingEngine`, `ContextConditionedNSADEngine`）を直接駆動する独立オラクル [`independent_wheel_oracle.py`](../../../audit/control-p2/independent_wheel_oracle.py) で全行・終端 `flush()`・運用集計を検証した（証跡：[`qa_d1_core_cli_oracle.json`](raw/qa_d1_core_cli_oracle.json), [`qa_d2_pr2_fixed_projection.json`](raw/qa_d2_pr2_fixed_projection.json), [`qa_d2_f3_http_wheel_oracle.json`](raw/qa_d2_f3_http_wheel_oracle.json), [`qa_d3_execution_routes.json`](raw/qa_d3_execution_routes.json)）。

### 5.1 `D1`：Core 単独配備（`replay-m_384-core-longest`）

`python -m nsad_control.replay core replay-m_384-core-longest` の全 `34,333` 行＋終端 `end` レコード（計 `34,334` 行）を直接 wheel 実行と突合し、**`68,671` 項目・不一致 `0`** を確認した。

| 運用状態 | 期待値 | 独立オラクル実測値 |
|---|---:|---:|
| 正常判定（`OBSERVED_NORMAL`） | 23,161 | **23,161** |
| 警報（`OBSERVED_ALARM`） | 11,129 | **11,129** |
| 未知レジーム（`OBSERVED_UNKNOWN_REGIME`） | 6 | **6** |
| 観測不能（`UNOBSERVABLE_MISSING_VALUE`） | 37 | **37** |
| 参照不足 HOLD（`REFERENCE_INSUFFICIENT_HOLD`） | 0 | **0** |

### 5.2 `D2`：タグ付き Core／Phase 2 配備（`replay-m_384-longest`）

1. **共通観測可能行 `34,089` 行の比較集計**：

| 指標 | 期待値 | 独立オラクル実測値 |
|---|---:|---:|
| 共通観測可能行数 | 34,089 | **34,089** |
| Core 警報行数 | 11,083 | **11,083** |
| Phase 2 警報行数 | 14,867 | **14,867** |
| Core 正常 → Phase 2 警報 | 4,011 | **4,011** |
| Core 警報 → Phase 2 正常 | 233 | **233** |

2. **固定投影 `314,603` 比較の再現と投影外 15 項目の独立補完検証（`CP2-OBS-02`）**：
   - 開発者が使用した MVP PR #2 固定投影（`d271efc0:audit/mvp/oracle.py`, SHA-256 `90605e85...`）を無変更で再現し、**`314,603` 比較・不一致 `0`** を確認した。
   - 一方、PR #2 投影は Control-P2 導入前のスキーマであるため、Control-P2 で追加された 15 種の由来・遷移窓・派生イベント・エクスポート項目は比較対象外であった。本監査では Gate 1 六観測器・Gate 2 Stage 1/Stage 2/監査・**全 `1,742` 件の四診断軸エピソード記録**・Phase 2 状態と HOLD・累積逸脱台帳・通知候補と返却位置・内部有効観測指数・前処理／通信途絶イベント・終端 `flush()`・`/api/snapshot` の `operational_summary` と同一性指紋・`/api/export/events.jsonl` 全 **`8,489` 件**・P2 新規 15 フィールドを網羅する **`248,832` 複合アサーション**を独立実行し、**不一致 `0`** を確認した。

### 5.3 `D3`：実行経路（`Standard` と実 `Optimized` の厳密区別）

- 本監査ホスト（`Intel(R) Xeon(R) CPU @ 2.30GHz`）で `NSAD_GATE1_PATH=Optimized` を要求すると、Core・Phase 2 とも `execution_info.path == "Standard"`（`reason: "unverified environment"`）へフォールバックすることを実測確認した。監査規約に従い、**フォールバックは `Optimized` 合格として一切計上せず、本監査における実 `Optimized` の独立実行は「未実行」**とする。
- 別途、開発者が適格機（AMD EPYC 9V74）で記録した [`alibaba_c5_replay.json`](../control-p2/alibaba_c5_replay.json) の `Optimized` 節を精査し、`routes == {"core": "Optimized", "phase2": "Optimized"}` の下で状態件数・`stream_digest`・`reference_digest`・共通観測可能行遷移表が本監査の独立 `Standard` 結果と完全一致していることを経路間記録照合として確認した。

---

## 6. `QA-E`：反事実タグ置換（P1b `R3` 6 窓）

P1b の事前登録選択規則（256 行共通ウォームアップ＋60 行連続評価窓、最小開始間隔 800 行、上位 3 窓ずつ）に従い、原データから独立に高負荷 3 窓（開始時刻 **`365,740`・`375,480`・`437,520` 秒**）と標準負荷 3 窓（開始時刻 **`407,780`・`416,230`・`483,310` 秒**）を抽出し、直接 wheel 実行および Control の 12 個の対配備（[`qa_e_control_r3_pairs.json`](raw/qa_e_control_r3_pairs.json)）の双方で検証した。

- **分岐前状態の完全一致と Core 不変性**：全 6 窓とも分岐直前（256 行終了時点）の Core・Phase 2・前処理器・アダプター状態指紋が観測側と反事実側で完全一致し、分岐後 60 行の物理入力差は **`0`**、Core 出力差も全 6 窓で **`0`** であった。

| 反事実タグ置換方向 | 比較行数 | 正常 → 警報 | 警報 → 正常 | 両方正常 | 両方警報 |
|---|---:|---:|---:|---:|---:|
| 高負荷 → 標準負荷（`high -> std`、3 窓計） | **180** | **68** | **1** | **104** | **7** |
| 標準負荷 → 高負荷（`std -> high`、3 窓計） | **180** | **1** | **40** | **117** | **22** |

> [!NOTE]
> 本試験は同一物理波形に対する指令条件（参照選択）の反事実的変更によって Phase 2 の正常性判定が設計どおり変化することを検証するものであり、実設備の故障検出率や誤警報率を測定するものではない。

---

## 7. `QA-F`：実データ配備・永続化の敵対的監査（実 `ext4` ＋ カーネル `tmpfs`）

[`probe_p2_adversarial.py`](../../../audit/control-p2/probe_p2_adversarial.py) および [`probe_p2_http_and_perf.py`](../../../audit/control-p2/probe_p2_http_and_perf.py) を `/dev/vda` 上の実 `ext4` に配置して検証した（証跡：[`qa_f1_f2_f4_adversarial.json`](raw/qa_f1_f2_f4_adversarial.json), [`qa_f3_h_http_and_perf.json`](raw/qa_f3_h_http_and_perf.json)）。

### 7.1 `F1`：同一性の拒否系と `unpickle` 前ゲート（`10/10` 合格）

| プローブ ID | 敵対的改変条件 | 結果 |
|---|---|---|
| `F1-01` | 原アーカイブ（`machine_meta.tar.gz` 等）のサイズ／SHA-256 不一致 | `extract` が即座に `ValueError` で拒否 |
| `F1-02` | 変換済み `samples.csv` の `prepare` 前改ざん、および配備後の CSV 1 バイト改ざん | `prepare`・`start`（HTTP 400）・`restore`（HTTP 400）すべて拒否 |
| `F1-03` | `equipment_id`・`stream_id` の変更（未受領改ざん／`READY` 再計算付き差し替え双方） | `start`／`restore` を HTTP 400 で拒否、稼働セッション・台帳無変更 |
| `F1-04` | 特徴量順序の入れ替え・単位（`%` → `ratio`）の変更 | 同上（HTTP 400 拒否・保存領域差分 0） |
| `F1-05a` / `05b` | `tag_source` 変更、および `tag_available_at > timestamp`（未来タグ混入 CSV） | 同上（HTTP 400／`prepare` `ValueError` で拒否） |
| `F1-06` | `reference` 区間・`reference_policy` の変更 | 同上（HTTP 400 拒否・保存領域差分 0） |
| `F1-07` | **静的参照 `.ref` の破損・入れ替え・悪意ある pickle 爆弾注入** | [`replay.py:418-421`](../../../backend/nsad_control/replay.py#L418-L421) が `load_reference()` 呼び出し前に `READY` と `bundle["models"]` の SHA-256 を検証するため、**`__reduce__` ペイロードは 1 度も実行されず**（マーカーファイル未生成）HTTP 400 で遮断 |
| `F1-08` | 異なる実データ配備間でのチェックポイント混在復元 | `reference_digest`／`deployment` 不一致により HTTP 400（`"the replay deployment has changed"`）で拒否 |
| `F1-09` | セッション稼働中の配備ファイル書換（`source_stamp` 検知）およびカタログ喪失時の復元拒否 | `advance`／`restore` とも HTTP 400 で拒否、既存チェックポイントと耐久台帳は無傷、配備復旧後に正常再開 |

### 7.2 `F2`・`F4`：配備作成トランザクションと信頼境界（実 `ext4` ＋ 実カーネル `tmpfs` `9/9` 合格）

- **検証した 9 境界**：①モデル書込中の `EIO`、②注入 `ENOSPC`、③**`unshare -Ur -m` による 128 KiB 実カーネル `tmpfs` マウント上の実 `ENOSPC`（`errno 28`）**、④改名前ステージングディレクトリ `fsync` 失敗、⑤改名後カタログ親 `fsync` 失敗（`READY` 未作成・一覧非表示・再試行で回復）、⑥**改名後・`READY` リンク前の `SIGKILL`**（未完成配備は一覧非表示；別設定での上書き再試行や破損 `.ref` は拒否し、同一仕様の再試行のみ検証後に `READY` 公開）、⑦**独立 2 プロセス同時 `prepare()` 競合**（`flock(LOCK_EX)` により 1 勝 1 拒否で直列化）、⑧配備ディレクトリ／メンバーの symlink 置換拒否、⑨`READY` リンク直後の最終 `fsync_dir_strict(target)` `EIO`（`CP2-OBS-01` 参照）。
- **信頼境界の明示（`CP2-OBS-01`）**：`NSAD_CONTROL_REPLAY_CATALOG` はオペレーターがオフライン CLI（`nsad_control.replay prepare`）で構築し HTTP サーバーからは**読取専用**で参照する静的カタログであり、Control-P1.1 の `NSAD_CONTROL_STORAGE`（単一バックエンド書込リース `I-9`・耐久台帳 `I-16`・発番 `I-17`）とは操作主体と排他責務が明確に分離されている。

### 7.3 `F3`：実データ評価中央（行 `17,166`）での保存・別プロセス復元・全行再演算照合

1. プロセス 1（`boot_id = ac3455ec...`）で `replay-m_384-longest` を全 `34,334` 記録完走させて連続実行基準を取得後、新セッションで行 `17,170` へ前方シーク（`98.27` 秒、`rev` 不変）→ 中央の行 **`17,166`** へ後方シーク（`2.03` 秒、`rev` 更新）し、旧 `rev` に対する全 6 変更 API が **HTTP 409** で拒否されることを確認した上で手動チェックポイントを保存した（保存時間 `2.08` 秒、合計サイズ `49,011,979` B）。
2. プロセス 1 を終了し、独立した別 OS プロセス 2（`boot_id = f34ec116...`）を起動した。まずカタログ内の `core.ref` を一時退避した状態で復元を要求すると **HTTP 400** で安全に拒否され、保存領域と台帳が無変更であることを確認した。
3. `core.ref` を戻してプロセス 2 から復元を実行すると、[`Session._verify_against_replay`](../../../backend/nsad_control/session.py#L992-L1013) による**行 `0`〜`17,165` の全行決定論的再演算照合が省略なく実行**された上で **HTTP 200**（所要 `71.78` 秒、`phase2_ledger_bit_identical: true`）で復元された。旧プロセスの `rev` は HTTP 409 で拒否され、WebSocket クライアントは先頭から再同期された。
4. 復元位置 `17,166` から終端 `34,334` まで再生完走させ、連続実行の `34,334` 記録と全フィールド比較（壁時計 `returned_wall_utc` と `latency_ms` を除く）した結果、観測値・四診断軸・累積台帳・イベントを含む**全 `34,334` 記録で不一致 `0`** を確認した。

---

## 8. `QA-G`：管制画面（実 Chromium）と WebSocket 通信監査

Headless Chromium（`Chrome/159.0.8154.6`）を実バックエンドおよび実 `ext4` カタログに接続し、[`probe_p2_browser.cjs`](../../../audit/control-p2/probe_p2_browser.cjs) で実データ完走と対話操作を検証した（証跡：[`qa_g_browser.json`](raw/qa_g_browser.json)、画面証跡 4 枚）。

| 確認項目 | 実 Chromium 検証結果 |
|---|---|
| 全行の順序と完全性 | WebSocket 経由で `0`〜`34,333`（観測 `34,333` 行＋終端 `1` 件）の **全 `34,334` 行を欠落・順序逆転・重複なく受信**（フッター `重複受信破棄 0 · 受信行 34334`、新規タブ再接続でも `34,334` 行完全再同期）。 |
| 5 特徴量と Gate 1 六観測器の分離 | パネル A に 5 特徴量（`cpu_util_percent %`, `mem_util_percent %`, `net_in normalized/10s`, `net_out normalized/10s`, `disk_io_percent %`＋生値併記）を描画し、パネル B（Core／Phase 2 各 1 基）には独立した六系統観測器（`JUMP`, `GRADUAL`, `DRIFT`, `RECONSTRUCTION`, `KERNEL`, `STRUCTURAL`）を描画。 |
| 記録実データと LIVE 監視の誤認防止 | トップバーに **`記録再生 REAL DATA REPLAY`**・`DEMO · SHADOW MODE`・`制御出力なし · NO CONTROL OUTPUT` を常時掲出し、時刻は `1970-01-01` の偽 UTC ではなく **`seconds from trace origin`（`691190 s`）** として表示。パネル A の `LIVE · 34332` は `INSPECT` に対する再生先頭追従モードを示し、`取得状態: 記録再生` が明示される。 |
| Phase 2 `HOLD` と Core/Phase 2 比較 | 行 `549`（`tier1_std_batch\|steady_active`）を `INSPECT` すると、Core `観測正常`（スコア `0.371`, 有効観測指数 `548`）に対し Phase 2 は **`判定保留`（`HOLD 保留中`、`参照に存在しないタグ · 代用判定なし`、有効観測指数 `未加算`、台帳 `231.31` 保持）** を正確に表示（[`p2_inspect_hold_1920.png`](screenshots/p2_inspect_hold_1920.png)）。比較表見出しの `CORE (K=3)` 固定表記のみ `CP2-MIN-01` として記録。 |
| 三つの時計・エピソード位置 | パネル F からエピソード詳細モーダルを開き、`seconds from trace origin`（`685330 s`〜`691190 s`）・`内部有効観測指数`（`33727`〜`34295`）・返却壁時計（`2026-12-11 19:25:44.715Z` @ `row 34333`）の 3 軸分離を確認。 |
| 反事実タグと模擬途絶の由来識別 | 反事実配備再生時にヘッダーへ **`COUNTERFACTUAL TAG`** バッジが掲出され（[`p2_counterfactual_tag_1920.png`](screenshots/p2_counterfactual_tag_1920.png)）、実データの取得ギャップ（`記録再生`＋インシデント記録）とオペレーター操作による **`模擬途絶 · SIMULATED OUTAGE`** が明確に区別されることを確認。 |
| UI シーク・保存・再起動再接続・復元 | `INSPECT row 549` から `row 549 へシーク` → `チェックポイント保存` → `バックエンド再起動`（`boot 9362e216` → `e2c7c390` への実 `os.execv` 再起動と WebSocket 自動再接続）→ UI `復元` ボタンによる別プロセス復元（`指紋一致 core true / phase2 true · 台帳ビット一致 true · wheel一致 true`）が一連の画面操作で完結。 |
| コンソールエラー・`1920`／`1280` 幅 | アプリケーションの `console.error` **`0` 件**、`pageerror` **`0` 件**、WebSocket フレーミングエラー **`0` 件**。`1920×1080`（[`p2_recorded_live_1920.png`](screenshots/p2_recorded_live_1920.png)）および `1280×1080`（[`p2_recorded_live_1280.png`](screenshots/p2_recorded_live_1280.png)、`docScrollWidth == 1280` で横溢れなし・全 8 パネル可視）を確認。 |
| タグなし Core 経路と UI の提供範囲 | UI シナリオ選択欄はタグ付き比較配備のみを掲載し、タグなし `replay-m_384-core-longest` を除外していることを確認。設計書・再生手順書・README・実装の提供範囲記述はすべて一致している（`CP2-OBS-04`）。 |

---

## 9. `QA-H`：性能・メモリ・長時間再生の評価

開発者報告値（AMD EPYC 9V74）を性能保証値として扱わず、本監査の 2-vCPU Intel Xeon 環境（実 `ext4`、`Standard` 経路、BLAS/OMP/MKL 1 スレッド）で独立実測した。

| 測定項目 | 本監査実測値（Intel Xeon 2 vCPU, `Standard`, 実 `ext4`） | 参考：開発者報告（AMD EPYC 9V74） |
|---|---|---|
| Core フレーム処理遅延（`p50` / `p95` / `p99`） | **`2.21 ms` / `4.38 ms` / `9.04 ms`**（平均 `2.53 ms`） | `1.12 ms` / `2.94 ms` / `6.87 ms`（Standard） |
| Phase 2 フレーム処理遅延（`p50` / `p95` / `p99`） | **`1.60 ms` / `3.43 ms` / `13.09 ms`**（平均 `1.97 ms`） | `0.65 ms` / `1.88 ms` / `7.07 ms`（Standard） |
| MAX 再生処理速度（`34,333` 行＋終端） | **`100.93 行/秒`**（完走 `340.16` 秒） | `160.8 行/秒`（Standard）／`166.8 行/秒`（Optimized） |
| バックエンド RSS 推移 | 待機 `230.5 MiB` → 開始 `406.5 MiB` → 25% `400.2 MiB` → 50% `412.8 MiB` → 75% `480.5 MiB` → **完走 `535.46 MiB`** | 完走約 `550`〜`552 MiB` |
| NSAD エンジン動的状態メモリ vs Control 履歴 | **Core `257,456 B`（`251.4 KiB`）／ Phase 2 `349,602 B`（`341.4 KiB`）** vs 出力履歴 JSONL `94.35 MB`（＋イベント `18.89 MB`） | Core `257,456 B` ／ Phase 2 `349,602 B` |
| ブラウザ（Chromium）メモリ・DOM 負荷 | 再生前 JS ヒープ `6.41 MiB`（DOM `1,498` ノード）→ **34,334 行受信後 `207.37 MiB`**（DOM **`3,698` ノード**、`100 ms` 描画間引きと 300 行窓により DOM は有界） | — |
| 中央 `17,166` 行チェックポイント保存 | **`2.08` 秒**・合計 **`49,011,979 B`**（うち `timeline.jsonl` `46.72 MB`、`core.ckpt` `931 KiB`、`phase2.ckpt` `589 KiB`） | `1.95` 秒・`49.01 MB` |
| シーク時間 ／ 別プロセス冷間復元時間 | 前方 `0 -> 17,170`：**`98.27` 秒** ／ 後方 `17,170 -> 17,166`（自動保存基点 `17,000` 利用）：**`2.03` 秒** ／ **別プロセス復元（全 `17,166` 行再演算照合込み）：`71.78` 秒** | 前方約 `82.3` 秒 ／ 別プロセス復元約 `42.1` 秒 |
| WebSocket 全履歴再同期量 | **`34,334` 行・`94,389,507 B`（`90.02 MiB`）・`144` バッチ・`4.10` 秒**（復元後も `94.39 MB`・`3.84` 秒） | 約 `94.39 MB` |
| 一時停止・再開時の行消失／重複 | `1x` 再生での 1 ティック停止安定、および MAX 再生途中の停止・再開で **行消失 `0`・重複 `0`** | 確認済 |

- **MAX 完走と 4 日間実時間連続稼働の区別**：4 日間相当（`345,600`〜`691,190` 秒）の記録トレースを MAX 速度で完走することと、実時間 `1x`（10 秒周期）で 4 日間連続稼働させることは別の検証である。通常速度での 4 日間連続稼働耐久は今回の受入必須条件ではないが、**未検証事項**として明示する。また履歴メモリ O(N) と復元時全行再演算コスト O(N) は今回の単一設備記録再生の契約内では問題ないが、将来の常時連続監視（Control-P3）における拡張課題（`CP2-OBS-03`）として分離記録する。

---

## 10. `QA-I`：既存保証（MVP・Control-P1・Control-P1.1）の非回帰検証

凍結ファイル（`observer.py`, `persistence.py`, `checkpoints.py`, `scenarios.py`, `synthetic.py`）の差分ゼロを確認した上で、`session.py`・`runner.py`・`app.py`・`frontend/` への新規カタログ統合が既存のセッション管理・永続化・発番・排他保証を一切破壊していないことを、**実 `ext4` 上での全ハーネス再実行**（状態機械走査は `NSAD_CONTROL_REPLAY_CATALOG` 有効状態で実行）により独立確認した。

| 非回帰項目 | 期待基準 | 本監査の実 `ext4` 独立実行結果 | 証跡 |
|---|---|---|---|
| バックエンド試験（`pytest`） | 既存 146＋新規試験（依頼時報告 159） | **`161 passed`**（既存 146 件無変更＋新規 `test_replay.py` 12 件・`test_alibaba_conversion.py` 3 件） | [`qa_i_static_and_tests.json`](raw/qa_i_static_and_tests.json) |
| フロントエンド試験＋本番ビルド | `7/7`＋ビルド成功 | **`7/7 passed`** ＋ `tsc --noEmit && vite build` 成功 | [`qa_i_static_and_tests.json`](raw/qa_i_static_and_tests.json) |
| 合成 7 シナリオ数値オラクル | `92,445` 比較・不一致 `0` | **`92,445` 比較・不一致 `0`**（Stage 2 遡及 6 行一致） | [`qa_i_synthetic_matrix.json`](raw/qa_i_synthetic_matrix.json) |
| 合成 7 シナリオ実 Chromium | `7/7` | **`7/7` シナリオ WS＝REST 一致・エラー `0`** | [`qa_i_synthetic_browser.json`](raw/qa_i_synthetic_browser.json) |
| 状態機械走査（実データカタログ有効下） | `130` 遷移・失敗 `0` | **`130` 遷移・失敗 `0`**（手動 37・台本 4・自動 63・拒否 6・発番停止 4） | [`qa_i_state_machine.json`](raw/qa_i_state_machine.json) |
| Control-P1 障害注入ハーネス | `15/15`＋揮発モデル＋実 `tmpfs` `ENOSPC` | **`15/15` 合格**・揮発 644 像違反 `0`・実カーネル `tmpfs` `ENOSPC` HTTP 503 回復 | [`qa_i_cp1_fault.json`](raw/qa_i_cp1_fault.json) |
| Control-P1 プロセス間排他ハーネス | `7/7` | **`7/7` 合格** | [`qa_i_concurrency.json`](raw/qa_i_concurrency.json) |
| Control-P1.1 初回発番・公開境界 | `50/50`＋SIGKILL 競合 `2/2` | **`50/50` 合格** ＋ 公開／発番 SIGKILL 競合 `2/2` 合格 | [`qa_i_control_p11.json`](raw/qa_i_control_p11.json) |
| PR #15〜#17 固定プローブ | `9/9` | **PR #15 `3/3`・PR #16 `3/3`・PR #17 `3/3`（計 `9/9` 合格）** | [`qa_i_pr15.json`](raw/qa_i_pr15.json), [`qa_i_pr16.json`](raw/qa_i_pr16.json), [`qa_i_pr17.json`](raw/qa_i_pr17.json) |
| D-33 `R01`〜`R03` | 全件維持 | **`R01` `4/4`・`R02` `10/10`・`R03` 意味論同一** | [`qa_i_d33_r01.json`](raw/qa_i_d33_r01.json), [`qa_i_d33_r02.json`](raw/qa_i_d33_r02.json), [`qa_i_d33_r03.json`](raw/qa_i_d33_r03.json) |
| `D33-A01` 根移動無変更プローブ | `4/4` | **`4/4` 合格**（`idle`, `play`, `seek`, `seek_scripted`） | [`qa_i_d33_rootmove.json`](raw/qa_i_d33_rootmove.json) |
| `D33-A02`／`A03`（`I-16`／`I-17`） | 維持 | `probe_view.py` `V1`〜`V3` 全合格（復元 HTTP 200・3 件一致）、`crash_model_audit.py` **`1,653` 像・違反 `0`・未コミット停止 `0`** | [`qa_i_d33_view.json`](raw/qa_i_d33_view.json), [`qa_i_d33_crashmodel.json`](raw/qa_i_d33_crashmodel.json) |
| 固定 wheel SHA-256 | 不変 | `df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0`（84 ファイル一致） | [`qa_i_static_and_tests.json`](raw/qa_i_static_and_tests.json) |

---

## 11. 新規所見・観察事項および最終判定

### 11.1 所見一覧（Critical：0 件 ／ Major：0 件 ／ Minor：1 件 ／ 観察事項：4 件）

#### `[Minor] CP2-MIN-01`：パネル D 比較表見出しにおける `CORE (K=3)` のハードコード表記

- **対象コミット**：`d758fc52aa07e136dc3edb52fc7281e8ea87be77`（[`frontend/src/components/Phase2.tsx`](../../../frontend/src/components/Phase2.tsx#L74) 74 行目）
- **関連契約**：UI 表示と稼働メタデータ（`/api/session/meta` `boundaries.core.regimes`）の整合性
- **再現手順**：`replay-m_384-longest` を起動し、パネル D（`PHASE 2 — 指令条件付き観測`）下部の Core／Phase 2 比較表ヘッダーを確認する。
- **実測結果**：[`replay.prepare()`](../../../backend/nsad_control/replay.py#L199) は `ReferenceFitConfig()` 既定値（`K=1`）で Core 参照を適合するため、実データ配備では `meta.boundaries.core.regimes == 1` であり、パネル B および比較表内の `REGIME` 行も正しく `0` を表示するが、`Phase2.tsx` 74 行目が合成シナリオ（`core_fit={"K": 3}`）前提の文字列 `<th>CORE (K=3)</th>` を固定描画している（[`p2_recorded_live_1920.png`](screenshots/p2_recorded_live_1920.png)）。
- **影響範囲**：パネル D 比較表の見出しラベル文字列のみ。エンジンの数値演算・閾値・状態判定・保存復元・他パネルの表示には一切影響しない。
- **修正または制約明示の必要性**：今回の単一設備ローカル再生受入（GO）は妨げない。後続の UI 軽微整備時に `meta?.boundaries.core.regimes` を参照して動的に `CORE (K=...)` を表示するよう修正することを推奨する。

#### 観察事項（`CP2-OBS-01`〜`04`）

1. **`CP2-OBS-01`（オフライン配備カタログと Control-P1.1 保存領域の信頼・耐久性境界）**
   - 対象：`d758fc52aa07e136dc3edb52fc7281e8ea87be77`（[`backend/nsad_control/replay.py:241-277`](../../../backend/nsad_control/replay.py#L241-L277)）
   - 内容：`NSAD_CONTROL_REPLAY_CATALOG` はオペレーター所有・HTTP 読取専用のオフライン配備領域である。`F2-09` で `os.link(marker, target / "READY")` 直後の最終 `fsync_dir_strict(target)` に `EIO` を注入した結果、`prepare()` は例外を返して失敗を通知し（全ペイロードはリンク前に `fsync` 済）、再起動前の VFS 上では `READY` が存在するため同 ID への再実行は `"catalogue ID already installed"` で拒否され、電源断による揮発 dentry 消失模擬後は不可視（0 件）に戻り再実行でクリーンに復旧することを確認した。またカタログ親ディレクトリ自体は事前作成済みであることを前提とする。運用上、カタログ準備はオフライン完了後にバックエンドへ公開する境界を維持すること。
2. **`CP2-OBS-02`（開発者の PR #2 固定投影オラクルにおける P2 新規フィールドの投影外領域）**
   - 対象：`d758fc52aa07e136dc3edb52fc7281e8ea87be77`（[`scripts/replay_oracle.py`](../../../scripts/replay_oracle.py)）
   - 内容：開発者の `replay_oracle.py` は MVP PR #2 の `oracle.py` を無変更で固定利用しているため（`314,603` 比較）、Control-P2 で追加された 15 種の由来・遷移窓・`events.jsonl`・スナップショット集計項目は比較対象外であった。本監査の [`independent_wheel_oracle.py`](../../../audit/control-p2/independent_wheel_oracle.py) で全 `248,832` 複合検証を実施し不一致 `0` を確認済みであり、製品欠陥はない。
3. **`CP2-OBS-03`（Control 側の全履歴メモリ保持 O(N) と復元時全行決定論的再演算コスト O(N)）**
   - 対象：`d758fc52aa07e136dc3edb52fc7281e8ea87be77`（[`backend/nsad_control/session.py:510,992-1013`](../../../backend/nsad_control/session.py#L992-L1013)）
   - 内容：NSAD エンジン内部状態は `34,333` 行後も `257 KiB`（Core）／`350 KiB`（Phase 2）と定数メモリ O(1) であるが、Control 側は全タイムライン履歴をメモリに保持し（終端 RSS `535.46 MiB`、WS 全件再同期 `94.39 MB`、ブラウザ JS ヒープ `207.37 MiB`）、別プロセス復元時には改ざん検知のため行 `0` からの全行再演算照合を実行する（行 `17,166` で Xeon `71.78` 秒／EPYC `42.1` 秒）。今回の 4 日分ローカル再生では完全に実用範囲内であるが、Control-P3（長期常時監視・複数設備）では履歴リング化および検証境界の設計課題として扱う。
4. **`CP2-OBS-04`（タグなし Core 単独 CLI とタグ付き比較 Web UI の役割分担）**
   - 対象：`d758fc52aa07e136dc3edb52fc7281e8ea87be77`（[`backend/nsad_control/replay.py:369-383`](../../../backend/nsad_control/replay.py#L369-L383), [`session.py:1158-1162`](../../../backend/nsad_control/session.py#L1158-L1162)）
   - 内容：タグなし配備（`tag_source: null`）は `python -m nsad_control.replay core` 専用、タグ付き配備は Core／Phase 2 並列比較 Web UI 対象として一貫して設計・文書化・実装されていることを確認した。

### 11.2 未検証事項と最終受入判定

- **未検証事項（保証範囲外として明示）**：
  1. 本監査者による適格 CPU（AMD EPYC 9V74）上での実 `Optimized` 経路の独立実行（非適格 Xeon 上の `Standard` フォールバックは合格不計上）。
  2. 通常速度（`1x` ＝ 10 秒周期）での 4 日間実時間連続稼働耐久。
  3. 実機ハードウェアの物理電源断およびストレージデバイスの揮発ライトキャッシュ耐性。
  4. `ext4`／`tmpfs` 以外のファイルシステム（XFS, Btrfs, NFS 等）およびブロック層 I/O 障害注入。

以上の 3 層独立検証（①親原本 13.5 億行を含む Alibaba v2018 原データからの独立前処理・因果 `C5` 再構成、②固定 wheel 公開 API 直接オラクルによる全フィールド数値一致、③実 `ext4`・実カーネル `tmpfs`・別プロセス復元・実 Chromium 34,334 行再生と Control-P1.1／MVP 全非回帰検証）において重大な欠陥（Critical／Major）は **0 件**であり、Control-P2（PR #22 `d758fc5`）を単一設備ローカル実データリプレイの受入範囲において **GO** と判定する。
