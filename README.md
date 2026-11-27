# HQPaper

日本語の自然文リクエストを Gemini API で検索クエリへ変換し、arXiv から収集した論文を学術メタデータ（Semantic Scholar / OpenAlex）で定量フィルタリングしたうえで、Gemini による定性評価・日本語要約・Markdown レポート出力までを行うパイプラインです。

## 主な機能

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

---

## セットアップ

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

---

## 使い方

### 基本実行

コマンドライン引数に日本語の検索文を渡して実行します。

```bash
.venv/bin/python -m src.main "フィジカルAIに関する論文"
```

引数を省略した場合は、`config.yaml` の `default_query` が使用されます。

```bash
.venv/bin/python -m src.main
```

### オプション

| オプション | 説明 |
| :--- | :--- |
| `--config PATH` | 設定ファイルのパス（デフォルト: `config.yaml`） |
| `--env PATH` | `.env` ファイルのパス（デフォルト: `.env`） |
| `--max-results N` | arXiv から取得する最大論文数を上書き |
| `--no-cache` | SQLite の既読キャッシュを無視して再取得 |

例:

```bash
.venv/bin/python -m src.main "マルチモーダルエージェントの最新研究" --max-results 10 --no-cache
```

---

## 設定 (`config.yaml`)

`config.yaml` で対象カテゴリ、使用モデル、フィルタ閾値、リクエスト間隔などを調整できます。

- `default_query`: 引数省略時のデフォルト検索文
- `categories`: 検索対象の arXiv カテゴリ（初期値: `["cs.AI"]`）
- `max_results`: 1 回の実行で取得する最大論文数
- `request_interval_seconds`: 外部 API へのリクエスト間隔（秒）
- `models`: クエリ生成・アブストラクト評価・PDF レビューに使用する Gemini モデル名
- `filter`: `min_h_index`、`min_citations_per_year`、`top_venues`、`top_institutions`、`allow_cold_start_bypass`
- `evaluation`: PDF 深掘りレビューの対象基準（`min_relevance_for_pdf`, `max_pdf_reviews`）
- `paths`: SQLite DB・PDF キャッシュ・Markdown レポートの保存先

---

## テスト

外部ネットワーク通信を行わないモックベースのユニットテストを実行できます。

```bash
.venv/bin/pytest -v
```

---

## ディレクトリ構成

```text
.
├── .env.example          # 環境変数テンプレート
├── .gitignore
├── README.md
├── config.yaml           # パイプライン設定
├── gemini_arxiv.md       # 実装計画書
├── pyproject.toml        # 依存関係・pytest設定
├── src/
│   ├── __init__.py
│   ├── collector.py      # Stage 1: arXiv論文収集・既読除外
│   ├── config.py         # 設定・環境変数ローダー
│   ├── evaluator.py      # Stage 3: Gemini評価・PDF深掘り要約
│   ├── filter.py         # Stage 2: 学術メタデータ取得・定量フィルタ
│   ├── main.py           # CLI・パイプライン実行
│   ├── models.py         # イミュータブルなデータモデル定義
│   ├── query_builder.py  # 日本語自然文 -> arXivクエリ変換
│   ├── reporter.py       # Markdownレポート生成
│   └── storage.py        # SQLiteキャッシュ管理
└── tests/
    └── test_pipeline.py  # ユニットテスト
```
