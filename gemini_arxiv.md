# Gemini連携型 高品質arXiv論文収集・評価パイプライン 実装計画書

## 1. プロジェクト概要
### 1.1 背景と目的
arXivには日々大量のプレプリント論文が投稿されるが、玉石混交であり、AI生成による低品質な論文や未検証の論文も多く含まれる。本システムは、学術メタデータによる**定量的フィルタリング**と、Gemini APIによる**定性的評価・構造化要約**を組み合わせることで、真に価値のある最新論文を自動収集・抽出することを目的とする。

### 1.2 システムアーキテクチャ（3段階パイプライン）
1. **Stage 1: 一次収集 (Discovery)**
   * `arxiv.py` または `pyalex` (OpenAlex) を用いて、対象カテゴリ・キーワードの新着論文メタデータを取得する。
2. **Stage 2: 定量フィルタリング (Quantitative Filtering)**
   * `semanticscholar` API および `pyalex` を用い、被引用数、トップ会議採択歴（Venue）、著者の実績（h-indexや所属機関）を照合し、低品質なノイズ論文を機械的に除外する。
3. **Stage 3: 定性評価・要約 (Qualitative Evaluation via Gemini API)**
   * フィルタを通過した論文のアブストラクト（および必要に応じてPDF本文）を Gemini API (`google-genai` SDK) に入力し、**Structured Outputs（構造化出力）** を用いて新規性・技術的妥当性・実務応用度をスコアリングし、日本語で構造化要約を生成する。

---

## 2. 使用技術スタック・ライブラリ選定

| レイヤー | ライブラリ / サービス | 選定理由 |
| :--- | :--- | :--- |
| **言語** | Python 3.11+ | 非同期処理 (`asyncio`) および各種SDKのサポートが充実しているため |
| **arXiv取得** | `arxiv` (`lukasschwab/arxiv.py`) | 軽量でクエリ検索・PDFダウンロードが容易 |
| **学術グラフ** | `semanticscholar` / `pyalex` | 被引用数・採択会議・著者h-index・査読済み版リンクの取得 |
| **LLM推論** | `google-genai` (Gemini API) | 長文コンテキスト（PDF直接入力可）とStructured Outputsによる高精度な評価・JSON出力 |
| **データ定義** | `pydantic` | Geminiの出力スキーマ定義およびパイプライン間のデータバリデーション |
| **保存先** | SQLite / Markdown / Notion API | 重複取得防止（キャッシュ）および最終レポート出力 |

---

## 3. 処理フローと評価基準の詳細

### 3.1 Stage 1 & 2: 定量フィルタリング基準（例）
APIコスト削減と精度担保のため、以下のいずれかを満たす論文のみをStage 3へ渡す（新着論文は被引用数が0のため、著者・所属ベースの評価を併用する）。

* **条件A（実績ベース）:** 著者のうち少なくとも1名が `h-index >= 10` または主要研究機関（トップ大学・テック企業研究所）に所属。
* **条件B（採択・引用ベース）:** `venue` にトップ会議（NeurIPS, ICML, ICLR, ACL, CVPR等）が含まれる、または公開後経過日数に対して被引用数が閾値以上。
* **条件C（コード公開）:** アブストラクト内にGitHub等の実装リポジトリURLが含まれている（再現性の担保）。

### 3.2 Stage 3: Gemini API による定性評価プロンプト設計
* **使用モデル:**
  * 一次スクリーニング（アブストラクト評価）: `gemini-2.5-flash`（高速・低コスト）
  * 詳細レビュー（PDF全文解析）: `gemini-2.5-pro`（高度な推論・数式や実験結果の妥当性検証）
* **出力スキーマ (Pydantic):**
  * `relevance_score` (1-10): 自身の研究・開発テーマとの関連度
  * `novelty_score` (1-10): 既存手法に対する新規性・独自性
  * `rigor_score` (1-10): 実験設計や評価指標の妥当性（誇大表現や根拠薄弱な主張の検知）
  * `summary_ja` (str): 3行でまとめた日本語概要（課題・提案手法・結果）
  * `key_contributions` (list[str]): 主な貢献ポイント
  * `is_recommended` (bool): 精読すべき論文かどうかの最終判定

---

## 4. ディレクトリ構成案

```text
arxiv-gemini-curator/
├── .env                    # GEMINI_API_KEY, S2_API_KEY, OPENALEX_EMAIL
├── pyproject.toml          # 依存関係管理 (uv / poetry)
├── config.yaml             # 検索クエリ、カテゴリ、フィルタ閾値設定
├── data/
│   ├── papers.db           # 処理済みarXiv ID・メタデータ管理用SQLite
│   └── pdfs/               # ダウンロードしたPDFの一時保存先
├── src/
│   ├── __init__.py
│   ├── collector.py        # Stage 1: arXiv / OpenAlex からの論文収集
│   ├── filter.py           # Stage 2: Semantic Scholar 連携・定量フィルタ
│   ├── evaluator.py        # Stage 3: Gemini API による評価・要約 (Structured Outputs)
│   ├── reporter.py         # 結果のMarkdown / Slack / Notion出力
│   └── main.py             # パイプライン全体のオーケストレーション
└── tests/
    └── test_pipeline.py    # モックを用いたユニットテスト
```

---

## 5. 実装スケジュール（フェーズ別）

### Phase 1: 環境構築と基本収集パイプライン（1〜2日目）
* [ ] `uv` または `pip` によるプロジェクト初期化（`arxiv`, `semanticscholar`, `pyalex`, `google-genai`, `pydantic` の導入）。
* [ ] SQLiteによる取得済み論文IDの重複排除機構の実装。
* [ ] `collector.py` の実装（指定カテゴリ・キーワードでの新着取得テスト）。

### Phase 2: 学術メタデータ連携と定量フィルタリング（3〜4日目）
* [ ] `filter.py` の実装。arXiv IDをキーにして Semantic Scholar / OpenAlex から著者情報・採択情報を取得。
* [ ] レートリミット対策（`tenacity` 等による指数バックオフリトライ、非同期並列処理の制御）の実装。
* [ ] フィルタリング閾値のチューニング（偽陰性を減らしつつスパム論文を弾く調整）。

### Phase 3: Gemini API 統合と構造化評価（5〜6日目）
* [ ] `evaluator.py` の実装。Pydanticモデルを用いた `response_schema` の定義。
* [ ] アブストラクトベースの一次評価（`gemini-2.5-flash`）の実装。
* [ ] 高スコア論文に対するPDFダウンロード＆Gemini File API（またはバイト列直接渡し）を用いた深掘り要約（`gemini-2.5-pro`）の実装。

### Phase 4: レポート出力と自動化・運用（7日目〜）
* [ ] `reporter.py` の実装（日次・週次のダイジェストMarkdownレポート自動生成）。
* [ ] GitHub Actions またはローカルcronによる定期実行の設定。
* [ ] 出力結果のフィードバックに基づくプロンプトおよびフィルタ基準の継続的改善。

---

## 6. 運用上の注意点・リスク対策
* **APIレートリミット:** Semantic Scholar APIはキーなしだと制限が厳しいため、無料のAPIキーを取得して設定することを推奨。OpenAlexは `User-Agent` にメールアドレスを設定することで高速なPolite Poolを利用可能。
* **新着論文のコールドスタート問題:** 投稿直後（数日以内）の論文は被引用数が0であり、Semantic Scholarへのインデックスも遅れる場合がある。そのため、新着枠については「著者の過去実績（OpenAlexの著者IDベース）」または「直接Gemini Flashでアブストラクトを足切りするルート」をバイパスとして設けることで取りこぼしを防ぐ。
* **トークンコスト管理:** いきなり全論文のPDFをLLMに投げるとコストが膨らむため、必ず「定量フィルタ → アブストラクト評価 → 厳選論文のみPDF全文解析」のファネル構造を維持する。