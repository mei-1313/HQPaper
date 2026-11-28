# HQPaper

[日本語](#japanese) | [English](#english)

---

<a id="japanese"></a>
## 日本語

日本語の自然文リクエストを Gemini API (`gemini-3.5-flash-lite`) で検索クエリへ変換し、arXiv / OpenAlex から収集した論文を定量・定性評価して、有望な論文の PDF を効率よく収集できるデスクトップアプリ＆パイプラインです。

### 主な機能

1. **日本語自然文からのクエリ・所属条件生成 (`src/query_builder.py`)**
   - 例: `「フィジカルAIに関する論文」`、`「日本株式市場でのローソク足分析」`、`「GAFAMの、フィジカルAIに関連する論文」`
   - Gemini Structured Outputs がテーマキーワード・最適な arXiv カテゴリ・必須制約条件（`AND` 結合）を自動生成します。
   - 企業グループや所属機関の指定がある場合は、構成組織名リスト（例: `GAFAM` → `Google`, `Apple`, `Meta`, `Amazon`, `Microsoft`）へ展開します。
2. **arXiv / OpenAlex 収集・PDF アクセス可否チェック (`src/collector.py`, `src/storage.py`)**
   - 通常の研究テーマ検索は arXiv API から、所属機関・企業条件がある場合は OpenAlex API からオープンアクセス優先で収集します。
   - 事前に PDF URL の疎通確認を行い、`403 Forbidden` や `404 Not Found` 等で直接保存できない論文を除外します。
   - GUI では「保存フォルダに存在する論文はスキップ」設定により、すでに手元に保存済みの論文を検索候補から除外できます。
3. **定量フィルタリング (`src/filter.py`)**
   - CLI / 通常モードでは Semantic Scholar / OpenAlex の情報およびアブストラクト内の実装リポジトリ URL に基づき絞り込みます（コールドスタートバイパス: 公開後 60 日以内＋未達時フォールバック）。
   - GUI では高速検索のため定量フィルタをスキップし、取得候補を直接 Gemini 評価へ渡します。
4. **Gemini API による軽量・厳密な定性評価 (`src/evaluator.py`)**
   - `gemini-3.5-flash-lite` により、関連度・新規性・妥当性（各 1〜10）、推奨判定（`is_recommended`）、所属機関サマリを構造化出力します。
   - トークン消費を抑えるため標準モードはスコア・判定のみ（`abstract_only`）で、関連度が `min_relevance_to_show`（デフォルト `6`）未満の無関係な論文は表示から除外します。
   - CLI 設定で `review_mode` を `"introduction_only"` または `"full_pdf"` に変更すると、Introduction 抽出レビューや PDF 全文レビューも利用できます。
5. **モダンなデスクトップ GUI (`src/gui.py`) & CLI (`src/main.py`, `src/reporter.py`)**
   - CustomTkinter 製の白・赤・黒基調のカード型 UI（初回起動ガイド、検索履歴、検索中止ボタン、時間・料金目安表示、保存フォルダ設定・エクスプローラー起動、重複スキップ付き PDF 保存、日本語エラー表示に対応）。

### セットアップ

Python 3.11 以上が必要です（動作確認環境: Python 3.12.3）。

```bash
# 1. 仮想環境の作成と依存パッケージのインストール
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. 環境変数ファイルの作成
cp .env.example .env
```

`.env` を編集し、API キーを設定してください（GUI 上の「APIキー設定」ボタンからも設定できます）。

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

* 初回起動時に `GEMINI_API_KEY` が未設定の場合は案内ダイアログが開きます。
* 指定した検索数 `K`（デフォルト `3`、最大 `10`）に対し `2倍`（最大 `20` 件）の候補を調査し、関連度・スコア上位 `K` 件をカード表示します。
* 「保存フォルダ設定」「保存フォルダを開く」や「PDFを保存」「PDFを一括保存」（保存済み PDF は自動スキップ）を利用できます（GUI 実行時は `.md` レポートファイルは保存しません）。

#### CLI で実行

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
| `--max-results N` | 取得する最大論文数を上書き |
| `--no-cache` | SQLite の既読キャッシュを無視して再取得 |

### 設定 (`config.yaml`)

- `default_query`: CLI 引数省略時のデフォルト検索文
- `categories`: デフォルトの arXiv カテゴリ（初期値: `["cs.AI"]`）
- `max_results`: 1 回の実行で取得する最大論文数（初期値: `3`）
- `request_interval_seconds`: 外部 API へのリクエスト間隔（秒）
- `models`: クエリ生成・評価に使用する Gemini モデル名（初期値: `gemini-3.5-flash-lite`）
- `filter`: `min_h_index`、`min_citations_per_year`、`top_venues`、`top_institutions`、`allow_cold_start_bypass`
- `evaluation`: `review_mode`（`"abstract_only"` / `"introduction_only"` / `"full_pdf"`）、`min_relevance_for_pdf`、`min_relevance_to_show`（初期値: `6`）、`max_pdf_reviews`
- `paths`: `db_path`、`pdf_dir`、`report_dir`、`export_dir`

### テスト

```bash
.venv/bin/pytest -v
```

### ライセンス

[MIT License](LICENSE)

---

<a id="english"></a>
## English

A Gemini-powered (`gemini-3.5-flash-lite`) desktop application and pipeline that translates Japanese natural-language queries into arXiv / OpenAlex searches, evaluates candidate papers, and downloads accessible PDFs.

### Key Features

1. **Natural-Language Query & Affiliation Expansion (`src/query_builder.py`)**
   - Translates Japanese queries (e.g., `"フィジカルAIに関する論文"`, `"日本株式市場でのローソク足分析"`, `"GAFAMの、フィジカルAIに関連する論文"`) into English keywords, arXiv categories, and `AND` constraints via Gemini Structured Outputs.
   - Expands organization groups dynamically into member institution lists (e.g., `GAFAM` → `Google`, `Apple`, `Meta`, `Amazon`, `Microsoft`).
2. **arXiv / OpenAlex Collection & PDF Accessibility Check (`src/collector.py`, `src/storage.py`)**
   - Queries arXiv for general topics, and OpenAlex (open-access preferred) when author affiliation/company constraints are specified.
   - Pre-checks PDF URLs and excludes papers blocked by publisher access restrictions (`403 Forbidden`) or missing PDFs (`404 Not Found`).
   - Optionally skips papers whose arXiv IDs already exist in the user's configured export folder.
3. **Quantitative Filtering (`src/filter.py`)**
   - Enriches papers with Semantic Scholar / OpenAlex metadata and repository URLs in CLI/standard mode (60-day cold-start bypass + zero-pass fallback), while GUI runs in fast mode for rapid screening.
4. **Lightweight Qualitative Evaluation (`src/evaluator.py`)**
   - Uses `gemini-3.5-flash-lite` to score relevance, novelty, and rigor (1–10), determine `is_recommended`, and summarize author affiliations.
   - Defaults to `abstract_only` to minimize token usage and filters out low-relevance papers (`relevance_score < min_relevance_to_show`, default `6`). Optional `introduction_only` and `full_pdf` review modes are also supported via `config.yaml`.
5. **Modern Desktop GUI (`src/gui.py`) & CLI (`src/main.py`, `src/reporter.py`)**
   - CustomTkinter card-based UI (white/red/black theme) featuring first-run onboarding, search history dropdown, search cancellation, real-time progress and time/cost estimates, export folder configuration & explorer launch, duplicate-skipping PDF downloads, and user-friendly Japanese error messages.

### Setup

Requires Python 3.11+ (verified on Python 3.12.3).

```bash
# 1. Create a virtual environment and install dependencies
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. Create your .env file
cp .env.example .env
```

Edit `.env` and set your API keys (or configure them directly via the "APIキー設定" button in the GUI):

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

- Opens a first-run guide if `GEMINI_API_KEY` is not yet configured.
- Fetches `2x` candidates (up to `20`) for the selected result count `K` (default `3`, max `10`) and displays the top `K` relevant paper cards.
- Supports configuring/opening the export folder and saving individual or batch PDFs while skipping already-saved papers (Markdown report files are not saved in GUI mode).

#### CLI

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
| `--max-results N` | Override maximum number of results |
| `--no-cache` | Ignore SQLite cache and re-fetch papers |

### Configuration (`config.yaml`)

- `default_query`: Default query when no CLI argument is provided
- `categories`: Default arXiv categories (`["cs.AI"]`)
- `max_results`: Maximum papers fetched per run (`3`)
- `request_interval_seconds`: Polite delay between external API calls (seconds)
- `models`: Gemini model names (`gemini-3.5-flash-lite`)
- `filter`: Thresholds for `min_h_index`, `min_citations_per_year`, `top_venues`, `top_institutions`, and `allow_cold_start_bypass`
- `evaluation`: `review_mode` (`"abstract_only"` / `"introduction_only"` / `"full_pdf"`), `min_relevance_for_pdf`, `min_relevance_to_show` (`6`), `max_pdf_reviews`
- `paths`: `db_path`, `pdf_dir`, `report_dir`, `export_dir`

### Testing

```bash
.venv/bin/pytest -v
```

### License

[MIT License](LICENSE)

---

## Directory Structure

```text
.
├── .env.example          # Environment variable template
├── .gitignore
├── LICENSE               # MIT License
├── README.md
├── config.yaml           # Pipeline configuration
├── gemini_arxiv.md       # Implementation plan
├── pyproject.toml        # Dependencies & pytest config
├── src/
│   ├── __init__.py
│   ├── collector.py      # Stage 1: arXiv/OpenAlex collection & PDF checks
│   ├── config.py         # Config & secret loaders
│   ├── errors.py         # Friendly Japanese error formatting
│   ├── evaluator.py      # Stage 3: Gemini evaluation & optional PDF review
│   ├── filter.py         # Stage 2: Academic metadata & quantitative filter
│   ├── gui.py            # CustomTkinter desktop GUI
│   ├── main.py           # CLI entrypoint & pipeline orchestration
│   ├── models.py         # Immutable Pydantic data models
│   ├── query_builder.py  # Japanese query -> arXiv/OpenAlex search plan
│   ├── reporter.py       # Markdown report generator (CLI)
│   └── storage.py        # SQLite persistence & search history
└── tests/
    └── test_pipeline.py  # Unit & E2E mocked tests
```
