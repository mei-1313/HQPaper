# ------------------------------------------------------------
# File: main.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""CLI entrypoint and pipeline orchestration for HQPaper."""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from src.collector import (
    collect_arxiv_papers,
    collect_existing_arxiv_ids_in_dir,
    collect_openalex_papers,
    exclude_seen_papers,
    filter_accessible_pdf_papers,
)
from src.config import load_config, load_secrets
from src.evaluator import evaluate_papers
from src.filter import enrich_and_filter_papers, merge_metadata
from src.models import AppConfig, EnvSecrets, EvaluatedPaper, FilterDecision, FilteredPaper
from src.query_builder import build_query_plan
from src.reporter import render_markdown_report, write_markdown_report
from src.storage import fetch_seen_ids, init_db, save_evaluated_paper


class SearchCancelledError(Exception):
    """Raised when a running paper search pipeline is cancelled by the user."""


async def run_pipeline(
    query_ja: str,
    config: AppConfig,
    secrets: EnvSecrets,
    use_cache: bool = True,
    save_report: bool = True,
    progress_callback: Callable[[int, str], None] | None = None,
    top_k: int | None = None,
    skip_existing_dir: str | Path | None = None,
    fast_mode: bool = False,
    cancel_event: threading.Event | None = None,
) -> tuple[Path | None, tuple[EvaluatedPaper, ...]]:
    """Execute the full 3-stage pipeline and return the report path and results."""
    if not secrets.gemini_api_key:
        raise ValueError(
            "GEMINI_API_KEY が設定されていません。.env ファイルまたは環境変数に設定してください。"
        )

    def _notify(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    def _check_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise SearchCancelledError("検索がキャンセルされました。")

    init_db(config.paths.db_path)
    seen_ids = fetch_seen_ids(config.paths.db_path) if use_cache else frozenset()
    saved_dir_ids = (
        collect_existing_arxiv_ids_in_dir(skip_existing_dir)
        if skip_existing_dir is not None
        else frozenset()
    )
    excluded_ids = seen_ids | saved_dir_ids

    # Stage 0: Translate Japanese prompt to structured arXiv query
    _check_cancelled()
    _notify(5, "Gemini で検索クエリを生成中...")
    plan = await asyncio.to_thread(
        build_query_plan,
        query_ja,
        config.categories,
        secrets.gemini_api_key,
        config.models.query_builder,
    )

    # Stage 1: Collect papers (OpenAlex for affiliation queries, arXiv otherwise)
    _check_cancelled()
    has_affiliation_filter = bool(
        plan.affiliation_country_code
        or plan.affiliation_type
        or plan.affiliation_names
        or plan.affiliation_constraint
    )
    if has_affiliation_filter:
        _notify(15, "OpenAlex から所属条件付きで論文を収集中...")
        raw_papers = await asyncio.to_thread(
            collect_openalex_papers,
            plan,
            config.max_results,
            secrets.openalex_email,
        )
        if not raw_papers:
            _notify(18, "arXiv から候補論文を収集中...")
            raw_papers = await asyncio.to_thread(
                collect_arxiv_papers,
                plan,
                config.max_results,
                config.request_interval_seconds,
            )
    else:
        _notify(15, "arXiv から論文を収集中...")
        raw_papers = await asyncio.to_thread(
            collect_arxiv_papers,
            plan,
            config.max_results,
            config.request_interval_seconds,
        )
    candidate_papers = exclude_seen_papers(raw_papers, excluded_ids)

    _check_cancelled()
    _notify(20, f"PDF のアクセス可否を確認中 ({len(candidate_papers)}件)...")
    candidate_papers = await filter_accessible_pdf_papers(
        candidate_papers, cancel_event=cancel_event
    )

    # Stage 2: Quantitative metadata enrichment and filtering (skipped in fast_mode)
    _check_cancelled()
    if fast_mode:
        _notify(50, f"高速モード: 定量フィルタをスキップ ({len(candidate_papers)}件)...")
        filtered_papers = tuple(
            FilteredPaper(
                paper=paper,
                metadata=merge_metadata(paper.abstract, None, None),
                decision=FilterDecision(
                    passed=True,
                    reasons=("Fast mode: direct Gemini evaluation",),
                    is_cold_start_bypass=True,
                ),
            )
            for paper in candidate_papers
        )
    else:
        _notify(25, f"定量フィルタリング開始 ({len(candidate_papers)}件)...")
        filtered_papers = await enrich_and_filter_papers(
            papers=candidate_papers,
            config=config.filter,
            s2_api_key=secrets.s2_api_key,
            openalex_email=secrets.openalex_email,
            request_interval_seconds=config.request_interval_seconds,
            progress_callback=progress_callback,
        )
    passed_count = sum(1 for item in filtered_papers if item.decision.passed)

    # Stage 3: Qualitative evaluation and PDF deep review via Gemini
    _check_cancelled()
    _notify(55, f"Gemini で定性評価開始 (通過 {passed_count}件)...")
    evaluated_papers = await evaluate_papers(
        filtered_papers=filtered_papers,
        plan=plan,
        api_key=secrets.gemini_api_key,
        eval_config=config.evaluation,
        abstract_model=config.models.abstract_evaluator,
        pdf_model=config.models.pdf_evaluator,
        pdf_dir=config.paths.pdf_dir,
        request_interval_seconds=config.request_interval_seconds,
        progress_callback=progress_callback,
    )

    _check_cancelled()
    _notify(98, "結果を保存中...")
    for item in evaluated_papers:
        save_evaluated_paper(config.paths.db_path, item)

    min_rel = config.evaluation.min_relevance_to_show
    relevant_results = tuple(
        e for e in evaluated_papers if e.evaluation.relevance_score >= min_rel
    )
    sorted_results = tuple(
        sorted(
            relevant_results,
            key=lambda e: (
                e.evaluation.is_recommended,
                e.evaluation.relevance_score,
                e.evaluation.novelty_score,
                e.evaluation.rigor_score,
            ),
            reverse=True,
        )
    )
    selected_results = sorted_results[:top_k] if top_k is not None else sorted_results

    if not save_report:
        _notify(100, "完了")
        return None, selected_results

    now = datetime.now(timezone.utc)
    markdown = render_markdown_report(
        plan=plan,
        evaluated_papers=evaluated_papers,
        total_collected=len(candidate_papers),
        total_filtered=passed_count,
        generated_at=now,
    )
    report_path = write_markdown_report(config.paths.report_dir, markdown, generated_at=now)
    return report_path, evaluated_papers


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="HQPaper: 日本語の検索文から高品質なarXiv論文を収集・評価するパイプライン"
    )
    parser.add_argument(
        "query",
        nargs="?",
        default=None,
        help="日本語の検索文（例: 'フィジカルAIに関する論文'）。省略時は config.yaml の default_query を使用",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="設定ファイルのパス (デフォルト: config.yaml)",
    )
    parser.add_argument(
        "--env",
        default=".env",
        help=".env ファイルのパス (デフォルト: .env)",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=None,
        help="arXiv から取得する最大論文数",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="SQLite の既読キャッシュを無視して再取得する",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)
    if args.max_results is not None:
        config = config.model_copy(update={"max_results": args.max_results})
    secrets = load_secrets(args.env)
    query_ja = args.query or config.default_query

    try:
        report_path, evaluated = asyncio.run(
            run_pipeline(
                query_ja=query_ja,
                config=config,
                secrets=secrets,
                use_cache=not args.no_cache,
            )
        )
    except ValueError as exc:
        print(f"設定エラー: {exc}", file=sys.stderr)
        return 1

    rec_count = sum(1 for e in evaluated if e.evaluation.is_recommended)
    print(f"完了: {len(evaluated)}件を評価し、{rec_count}件を推奨しました。")
    print(f"レポート出力先: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
