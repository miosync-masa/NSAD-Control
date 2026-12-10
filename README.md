# NSAD-Control

**Λ³-NSAD を観測エンジンとして使う、リアルタイム設備監視・構造診断・運用デモ用の管制インターフェース（MVP）。**
デモ／シャドーモード専用で、実設備への制御指令は一切出さない。

![管制画面（総合デモ・構造的逸脱区間を INSPECT）](docs/screenshots/01_overview_structural_deviation.png)

* バックエンド：Python 3.13 / FastAPI / WebSocket（`backend/`）
* フロントエンド：React / TypeScript / Vite、ECharts と SVG（`frontend/`）
* NSAD 本体とは完全分離：P1 承認ソース `cc892877e63a3080b7bddf575c0b965f155cbbb3` から再現ビルドした wheel
  （SHA-256 `c6c5afe33d321ec8a023a7d8ef057db4de4bd377e4073dbc3f596a03692457bf`）を公開 API 経由でのみ使用。
  数学実装の複製・内部状態の書き換え・エンジン改変・閾値変更は行わない。

## クイックスタート

必要なもの：Python 3.13、Node.js 22、git（NSAD 公開リポジトリから固定コミットを取得するため）。

```bash
scripts/setup.sh
```

```bash
.venv/bin/python -m nsad_control
```

ブラウザで <http://127.0.0.1:8765/> を開き、シナリオを選んで「開始 START」→「▶ 再生」。
1920×1080 を基準に設計（「全画面」ボタンあり）。狭い画面では縦積みに切り替わる。

開発時（ホットリロード）：バックエンドを起動したまま `cd frontend && npm run dev` → <http://127.0.0.1:5173/>。

## 画面構成

| | パネル | 内容 |
|---|---|---|
| A | 設備テレメトリ | エンジン入力の実波形、設備 ID・元 frame ID・採取時刻、取得状態・再生速度・欠損 |
| B | GATE 1 六系統観測器 | Jump / Gradual / Drift / Reconstruction / Kernel / Structural の実出力、合成スコアと判定境界、レジーム、未知状態 |
| C | GATE 2 構造診断 | Stage 1 / Stage 2 / 監査、Location・Variance・Coupling・Temporal の四診断軸、支配的センサー・符号。未実行・未確定・観測不能・ゼロを区別 |
| D | PHASE 2 指令条件付き観測 | 現在タグと支持済みタグ、HOLD、タグ切替履歴、同一入力に対するコアとの比較 |
| E | 累積逸脱台帳 | `frozen_cumulative_ledger` の時系列、HOLD 中の保持、エポック、チェックポイント・復元・シーク位置、復元後の連続性 |
| F | 診断・通知管理 | エピソード・通知候補・遡及記録（観測時刻／内部有効観測指数／返却時刻）、通信途絶インシデント、「未通知 ≠ 正常」 |
| G | SYSTEM INTEGRITY | ソースコミット、wheel SHA-256、RECORD 再検証、実行経路、同一性指紋、処理時間、状態メモリ、チェックポイント |

最上部の大型表示は、表示中の行に対する**エンジン自身の運用状態**（観測正常 / 逸脱検知 / 未知状態 / 判定保留 /
観測不能 / 通信途絶）。バックエンドとの接続が切れると「接続断」になり、値は表示しない。

## ドキュメント

* [アーキテクチャ](docs/architecture.md)
* [API 接続仕様](docs/api_contract.md)
* [デモシナリオと再現手順](docs/demo_scenarios.md)（結果：[scenario_report.json](docs/scenario_report.json)）
* [公開 API で取得できる項目／できない項目](docs/nsad_field_mapping.md)
* [設計判断の記録](docs/design_decisions.md)
* [スクリーンショット](docs/screenshots/)

## 試験と CI

```bash
cd backend && ../.venv/bin/python -m pytest && ../.venv/bin/ruff check .
```

```bash
cd frontend && npm run build
```

`tests/` は、REST と WebSocket の接続（再接続での重複なし・ギャップなし）、厳格 JSON（NaN 不出力）、再生のまとめ方に
よらない結果の同一性、後方シークの再演算一致、チェックポイント復元後の継続のビット一致、改ざんチェックポイントの拒否、
パス逸脱の拒否、通信途絶インシデントの集計、**バックエンドプロセスを SIGKILL して別プロセスで復元した結果が
中断なしの実行と一致すること**を検証する。CI（`.github/workflows/ci.yml`）は NSAD wheel を固定コミットから
再ビルドして SHA-256 を照合したうえで、同じ試験とフロントエンドの型検査・ビルドを実行する。

## 運用上の原則（実装での担保）

* デモ／シャドーモード専用。制御出力なし。バックエンドは既定で 127.0.0.1 のみで待ち受ける。
* 入力順序と状態はバックエンドで一元管理。WebSocket はカーソル方式で、再接続は処理を起動しない。
* 非有限値は JSON `null`、観測状態を併記。`null` を 0 として表示しない。
* 受信した全行を保持し、描画は標本化するだけ（描画負荷で観測フレームを落とさない）。
* チャンクサイズは 1 行固定。flush は有限ストリームの終端のみ。
* チェックポイントは信頼できるローカル保存先のみ（ID 検証・SHA-256 照合後に読み込み、アップロード口なし）。
* 閾値変更・スコア捏造なし。合成データと実データは常に明示。

## ライセンス・素材

UI の図形（六角形・グリッド・回路線）はすべて本リポジトリの SVG/CSS。フォントは Noto Serif JP と IBM Plex Mono
（いずれも SIL Open Font License, `@fontsource` で同梱）。既存作品のロゴ・画像・固有素材は使用していない。
