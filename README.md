# HQPaper

[日本語](#japanese) | [English](#english)

---

<a id="japanese"></a>
## 日本語

日本語の自然文リクエストを Gemini API で検索クエリへ変換し、arXiv から収集した論文を学術メタデータ（Semantic Scholar / OpenAlex）で定量フィルタリングしたうえで、Gemini による定性評価・日本語要約・Markdown レポート出力までを行うパイプラインです。

### 主な機能

1. **日本語自然文からのクエリ生成 (`src/query_builder.py`)**
   - 例: `「フィジカルAIに関する論文」` のような日本語の文章を Gemini (`gemini-2.5-flash`) が解釈し、英語の専門用語・類義語を展開した arXiv 検索クエリを自動生成します。
2. **arXiv 論文収集と重複排除 (`src/collector.py`, `src/storage.py`)**
   - `arxiv` ライブラリを用いて対象カテゴリ（デフォルト: `cs.AI`）から新着論文を収集し、SQLite (`data/papers.db`) で取得済み ID をキャッシュして重複処理を防ぎます。
3. **定量フィルタリング (`src/filter.py`)**
   - Semantic Scholar / OpenAlex の情報およびアブストラクト内の実装リポジトリ URL に基づき、以下の基準で論文を絞り込みます。
     - **条件A（実績ベース）**: 著者の `h-index >= 10` または主要研究機関への所属
     - **条件B（採択・引用ベース）**: トップ会議への採択歴、または経過年数に対する被引用数
     - **条件C（コード公開）**: GitHub / GitLab / Hugging Face 等の URL 記載
     - **コールドスタートバイパス**: 投稿から 14 日以内で外部グラフ未登録の新着論文はバイパス通過
4. **Gemini API による定性評価・深掘りレビュー (`src/evaluator.py`)**
   - 一次評価（`gemini-2.5-flash`）で関連度・新規性・妥当性（各 1〜10）と日本語 3 行要約を構造化出力します。
   - 精読推奨かつ関連度の高い上位論文については PDF を取得し、`gemini-2.5-pro` による全文深掘りレビューを生成します。
5. **Markdown レポート出力 (`src/reporter.py`)**
   - 評価結果を `reports/report_YYYYMMDD_HHMMSS.md` として出力します。

### セットアップ

Python 3.11 以上が必要です（動作確認環境: Python 3.12.3）。

```bash
# 1. 仮想環境の作成と依存パッケージのインストール
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. 環境変数ファイルの作成
cp .env.example .env
```

`.env` を編集し、API キーを設定してください。

```env
# 必須: Google AI Studio で取得した Gemini API キー
GEMINI_API_KEY=your_gemini_api_key_here

# 任意（推奨）: Semantic Scholar API キー
S2_API_KEY=

# 任意（推奨）: OpenAlex Polite Pool 用のメールアドレス
OPENALEX_EMAIL=
```

### 使い方

#### デスクトップ GUI で実行

```bash
.venv/bin/python -m src.gui
```

白地に赤・黒を基調としたモダンなカード型デスクトップアプリ（CustomTkinter）が起動し、日本語の検索文入力・検索数指定（デフォルト `3`）・「APIキー設定」「保存フォルダ設定」「保存フォルダを開く」・検索実行・論文ごとのリンククリック／個別 PDF 保存・全論文の PDF 一括保存が行えます（GUI 実行時は `.md` レポートファイルは保存しません）。

#### CLI で実行

コマンドライン引数に日本語の検索文を渡して実行します。

```bash
.venv/bin/python -m src.main "フィジカルAIに関する論文"
```

引数を省略した場合は、`config.yaml` の `default_query` が使用されます。

```bash
.venv/bin/python -m src.main
```

| オプション | 説明 |
| :--- | :--- |
| `--config PATH` | 設定ファイルのパス（デフォルト: `config.yaml`） |
| `--env PATH` | `.env` ファイルのパス（デフォルト: `.env`） |
| `--max-results N` | arXiv から取得する最大論文数を上書き |
| `--no-cache` | SQLite の既読キャッシュを無視して再取得 |

### 設定 (`config.yaml`)

- `default_query`: 引数省略時のデフォルト検索文
- `categories`: 検索対象の arXiv カテゴリ（初期値: `["cs.AI"]`）
- `max_results`: 1 回の実行で取得する最大論文数
- `request_interval_seconds`: 外部 API へのリクエスト間隔（秒）
- `models`: クエリ生成・アブストラクト評価・PDF レビューに使用する Gemini モデル名
- `filter`: `min_h_index`、`min_citations_per_year`、`top_venues`、`top_institutions`、`allow_cold_start_bypass`
- `evaluation`: PDF 深掘りレビューの対象基準（`review_mode`: `"introduction_only"` / `"full_pdf"` / `"abstract_only"`, `min_relevance_for_pdf`, `max_pdf_reviews`）
- `paths`: SQLite DB・PDF キャッシュ・Markdown レポートの保存先

### テスト

```bash
.venv/bin/pytest -v
```

---

<a id="english"></a>
## English

A Gemini-powered pipeline that translates Japanese natural-language queries into arXiv searches, filters papers using academic metadata (Semantic Scholar / OpenAlex), and generates structured Japanese evaluations and Markdown reports.

### Key Features

1. **Natural-Language Query Translation (`src/query_builder.py`)**
   - Converts Japanese research requests (e.g., `"フィジカルAIに関する論文"`) into English technical keywords and valid arXiv search queries using Gemini (`gemini-2.5-flash`) with Structured Outputs.
2. **arXiv Paper Collection & Deduplication (`src/collector.py`, `src/storage.py`)**
   - Collects recent papers from target arXiv categories (default: `cs.AI`) via `arxiv`, while caching processed IDs in SQLite (`data/papers.db`) to avoid duplicate processing.
3. **Quantitative Filtering (`src/filter.py`)**
   - Enriches papers with Semantic Scholar / OpenAlex metadata and checks repository URLs in abstracts:
     - **Condition A (Author Track Record)**: At least one author with `h-index >= 10` or affiliated with a top research institution.
     - **Condition B (Venue / Citations)**: Accepted at a top venue or meets citation velocity thresholds.
     - **Condition C (Code Availability)**: Contains a GitHub, GitLab, or Hugging Face URL in the abstract.
     - **Cold-Start Bypass**: Brand-new preprints (<= 14 days old) not yet indexed by external graphs are passed through to Stage 3.
4. **Qualitative Evaluation & PDF Deep Review (`src/evaluator.py`)**
   - Scores relevance, novelty, and rigor (1–10) and generates a 3-line Japanese summary with `gemini-2.5-flash`.
   - Downloads PDFs for top recommended papers and produces a detailed full-text review with `gemini-2.5-pro`.
5. **Markdown Reporting (`src/reporter.py`)**
   - Outputs structured digest reports to `reports/report_YYYYMMDD_HHMMSS.md`.

### Setup

Requires Python 3.11+ (verified on Python 3.12.3).

```bash
# 1. Create a virtual environment and install dependencies
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. Create your .env file
cp .env.example .env
```

Edit `.env` and set your API keys:

```env
# Required: Gemini API key from Google AI Studio
GEMINI_API_KEY=your_gemini_api_key_here

# Optional (recommended): Semantic Scholar API key
S2_API_KEY=

# Optional (recommended): Email for OpenAlex Polite Pool
OPENALEX_EMAIL=
```

### Usage

#### Desktop GUI

```bash
.venv/bin/python -m src.gui
```

Launches a modern card-based desktop app (CustomTkinter, white/red/black theme) with a Japanese query input, result count selector (default `3`), "APIキー設定", "保存フォルダ設定", and "保存フォルダを開く" buttons, search button, paper cards with clickable arXiv/PDF links, per-paper PDF save buttons, and a batch PDF download button (Markdown report files are not saved in GUI mode).

#### CLI

Pass a Japanese natural-language query via the CLI:

```bash
.venv/bin/python -m src.main "フィジカルAIに関する論文"
```

If omitted, `default_query` from `config.yaml` is used:

```bash
.venv/bin/python -m src.main
```

| Option | Description |
| :--- | :--- |
| `--config PATH` | Path to config file (default: `config.yaml`) |
| `--env PATH` | Path to `.env` file (default: `.env`) |
| `--max-results N` | Override maximum number of arXiv results |
| `--no-cache` | Ignore SQLite cache and re-fetch papers |

### Configuration (`config.yaml`)

- `default_query`: Default query when no CLI argument is provided
- `categories`: Target arXiv categories (default: `["cs.AI"]`)
- `max_results`: Maximum papers fetched per run
- `request_interval_seconds`: Polite delay between external API calls (seconds)
- `models`: Gemini model names for query building, abstract evaluation, and PDF review
- `filter`: Thresholds for `min_h_index`, `min_citations_per_year`, `top_venues`, `top_institutions`, and `allow_cold_start_bypass`
- `evaluation`: Criteria for PDF review (`review_mode`: `"introduction_only"` / `"full_pdf"` / `"abstract_only"`, `min_relevance_for_pdf`, `max_pdf_reviews`)
- `paths`: Output paths for SQLite DB, cached PDFs, and Markdown reports

### Testing

Run the mocked unit and end-to-end tests (no external network calls):

```bash
.venv/bin/pytest -v
```

---

## Directory Structure

```text
.
├── .env.example          # Environment variable template
├── .gitignore
├── README.md
├── config.yaml           # Pipeline configuration
├── gemini_arxiv.md       # Implementation plan
├── pyproject.toml        # Dependencies & pytest config
├── src/
│   ├── __init__.py
│   ├── collector.py      # Stage 1: arXiv collection & deduplication
│   ├── config.py         # Config & secret loaders
│   ├── evaluator.py      # Stage 3: Gemini evaluation & PDF review
│   ├── filter.py         # Stage 2: Academic metadata & quantitative filter
│   ├── main.py           # CLI entrypoint & orchestration
│   ├── models.py         # Immutable Pydantic data models
│   ├── query_builder.py  # Japanese query -> arXiv query translation
│   ├── reporter.py       # Markdown report generator
│   └── storage.py        # SQLite persistence layer
└── tests/
    └── test_pipeline.py  # Unit & E2E mocked tests
```
