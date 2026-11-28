# ------------------------------------------------------------
# File: filter.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Stage 2: Quantitative metadata enrichment and rule-based filtering."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime, timezone
import pyalex
from semanticscholar import SemanticScholar
from tenacity import retry, stop_after_attempt, wait_exponential

from src.models import (
    AuthorMetrics,
    FilterConfig,
    FilterDecision,
    FilteredPaper,
    PaperMetadata,
    RawPaper,
)

_CODE_URL_PATTERN = re.compile(
    r"https?://(?:github\.com|gitlab\.com|huggingface\.co)/[^\s\)\],;\"'<>]+",
    re.IGNORECASE,
)


def extract_code_urls(text: str) -> tuple[str, ...]:
    """Pure function that extracts unique repository URLs from text."""
    found = _CODE_URL_PATTERN.findall(text)
    cleaned = tuple(dict.fromkeys(url.rstrip(".,;:") for url in found))
    return cleaned


def evaluate_filter_rules(
    paper: RawPaper,
    metadata: PaperMetadata,
    config: FilterConfig,
    now: datetime | None = None,
) -> FilterDecision:
    """Pure function evaluating quantitative criteria (Conditions A, B, C, and cold-start)."""
    ref_now = now or datetime.now(timezone.utc)
    published = (
        paper.published_at
        if paper.published_at.tzinfo is not None
        else paper.published_at.replace(tzinfo=timezone.utc)
    )
    age_days = max((ref_now - published).days, 0)
    reasons: list[str] = []

    # Condition A: Author h-index or top institution affiliation
    top_inst_lower = tuple(inst.lower() for inst in config.top_institutions)
    for author in metadata.author_metrics:
        if author.h_index is not None and author.h_index >= config.min_h_index:
            reasons.append(f"Condition A: {author.name} h-index={author.h_index}")
            break
        if any(
            inst in aff.lower()
            for aff in author.affiliations
            for inst in top_inst_lower
        ):
            reasons.append(f"Condition A: {author.name} top institution")
            break

    # Condition B: Top venue or citation velocity
    if metadata.venue:
        venue_lower = metadata.venue.lower()
        if any(v.lower() in venue_lower for v in config.top_venues):
            reasons.append(f"Condition B: venue={metadata.venue}")

    age_years = max(age_days / 365.0, 0.25)
    citations_per_year = metadata.citation_count / age_years
    if metadata.citation_count > 0 and citations_per_year >= config.min_citations_per_year:
        reasons.append(
            f"Condition B: citations={metadata.citation_count} ({citations_per_year:.1f}/yr)"
        )

    # Condition C: Code repository URL present in abstract
    if metadata.has_code_url:
        reasons.append("Condition C: code repository URL found")

    if reasons:
        return FilterDecision(passed=True, reasons=tuple(reasons), is_cold_start_bypass=False)

    # Cold-start bypass for recent preprints not yet indexed or cited
    is_unindexed = metadata.citation_count == 0 and len(metadata.author_metrics) == 0
    if config.allow_cold_start_bypass and age_days <= 60 and is_unindexed:
        return FilterDecision(
            passed=True,
            reasons=("Cold-start bypass: recent preprint awaiting indexing",),
            is_cold_start_bypass=True,
        )

    return FilterDecision(
        passed=False,
        reasons=("Did not meet quantitative thresholds",),
        is_cold_start_bypass=False,
    )


def apply_zero_pass_fallback(
    filtered_papers: tuple[FilteredPaper, ...],
) -> tuple[FilteredPaper, ...]:
    """Pure function ensuring Stage 3 runs even when strict quantitative filters reject all items."""
    if not filtered_papers or any(item.decision.passed for item in filtered_papers):
        return filtered_papers
    return tuple(
        item.model_copy(
            update={
                "decision": FilterDecision(
                    passed=True,
                    reasons=("Fallback: passed to Stage 3 (no strict threshold match)",),
                    is_cold_start_bypass=True,
                )
            }
        )
        for item in filtered_papers
    )


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=2, max=10))
def _fetch_s2_paper_sync(arxiv_id: str, s2_api_key: str | None) -> PaperMetadata | None:
    client = SemanticScholar(api_key=s2_api_key) if s2_api_key else SemanticScholar()
    try:
        s2_paper = client.get_paper(f"ARXIV:{arxiv_id}")
    except Exception:
        return None
    if not s2_paper:
        return None

    authors = tuple(
        AuthorMetrics(
            name=getattr(a, "name", "") or "",
            h_index=getattr(a, "hIndex", None),
            affiliations=tuple(getattr(a, "affiliations", None) or ()),
        )
        for a in (getattr(s2_paper, "authors", None) or ())
    )
    return PaperMetadata(
        citation_count=getattr(s2_paper, "citationCount", 0) or 0,
        venue=getattr(s2_paper, "venue", None) or None,
        author_metrics=authors,
    )


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=2, max=10))
def _fetch_openalex_sync(arxiv_id: str, openalex_email: str | None) -> PaperMetadata | None:
    if openalex_email:
        pyalex.config.email = openalex_email
    try:
        works = pyalex.Works().filter(ids={"openalex": f"https://arxiv.org/abs/{arxiv_id}"}).get()
    except Exception:
        return None
    if not works:
        return None
    work = works[0]
    authorships = work.get("authorships") or []
    authors = tuple(
        AuthorMetrics(
            name=(a.get("author") or {}).get("display_name", ""),
            affiliations=tuple(
                inst.get("display_name", "")
                for inst in (a.get("institutions") or [])
                if inst.get("display_name")
            ),
        )
        for a in authorships
    )
    primary_loc = work.get("primary_location") or {}
    source = primary_loc.get("source") or {}
    return PaperMetadata(
        citation_count=work.get("cited_by_count") or 0,
        venue=source.get("display_name"),
        author_metrics=authors,
    )


def merge_metadata(
    abstract: str,
    s2_meta: PaperMetadata | None,
    oa_meta: PaperMetadata | None,
) -> PaperMetadata:
    """Pure function merging Semantic Scholar, OpenAlex, and abstract code URLs."""
    code_urls = extract_code_urls(abstract)
    citation_count = max(
        s2_meta.citation_count if s2_meta else 0,
        oa_meta.citation_count if oa_meta else 0,
    )
    venue = (s2_meta.venue if s2_meta and s2_meta.venue else None) or (
        oa_meta.venue if oa_meta and oa_meta.venue else None
    )
    authors = (
        s2_meta.author_metrics
        if s2_meta and s2_meta.author_metrics
        else (oa_meta.author_metrics if oa_meta else ())
    )
    return PaperMetadata(
        citation_count=citation_count,
        venue=venue,
        author_metrics=authors,
        has_code_url=bool(code_urls),
        code_urls=code_urls,
    )


async def enrich_and_filter_papers(
    papers: tuple[RawPaper, ...],
    config: FilterConfig,
    s2_api_key: str | None = None,
    openalex_email: str | None = None,
    request_interval_seconds: float = 2.0,
    progress_callback: Callable[[int, str], None] | None = None,
) -> tuple[FilteredPaper, ...]:
    """Fetch external academic metadata politely with interval throttling and apply rules."""
    interval = max(request_interval_seconds, 1.5)
    results: list[FilteredPaper] = []
    total = len(papers)

    for idx, paper in enumerate(papers):
        if progress_callback and total > 0:
            pct = 25 + int((idx / total) * 30)
            progress_callback(pct, f"定量フィルタリング中 ({idx + 1}/{total}件)...")
        if idx > 0:
            await asyncio.sleep(interval)
        # S2 and OpenAlex are separate domains, so query both concurrently per paper
        s2_meta, oa_meta = await asyncio.gather(
            asyncio.to_thread(_fetch_s2_paper_sync, paper.arxiv_id, s2_api_key),
            asyncio.to_thread(_fetch_openalex_sync, paper.arxiv_id, openalex_email),
        )

        merged = merge_metadata(paper.abstract, s2_meta, oa_meta)
        decision = evaluate_filter_rules(paper, merged, config)
        results.append(FilteredPaper(paper=paper, metadata=merged, decision=decision))

    return apply_zero_pass_fallback(tuple(results))
