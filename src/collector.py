"""Stage 1: Collect candidate papers from arXiv with rate-limit compliance."""

from __future__ import annotations

from datetime import timezone
import arxiv

from src.models import RawPaper, SearchQueryPlan


def normalize_arxiv_id(entry_id: str) -> str:
    """Extract canonical arXiv ID without version suffix (e.g., 2501.12345)."""
    raw = entry_id.rstrip("/").split("/")[-1]
    if "v" in raw:
        base, _, suffix = raw.rpartition("v")
        if suffix.isdigit():
            return base
    return raw


def exclude_seen_papers(
    papers: tuple[RawPaper, ...],
    seen_ids: frozenset[str],
) -> tuple[RawPaper, ...]:
    """Pure function that filters out papers already stored in the cache."""
    return tuple(p for p in papers if p.arxiv_id not in seen_ids)


def _to_raw_paper(result: arxiv.Result) -> RawPaper:
    published = result.published
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return RawPaper(
        arxiv_id=normalize_arxiv_id(result.entry_id),
        title=" ".join(result.title.split()),
        abstract=" ".join(result.summary.split()),
        authors=tuple(author.name for author in result.authors),
        published_at=published,
        categories=tuple(result.categories),
        pdf_url=result.pdf_url or "",
        entry_url=result.entry_id,
    )


def collect_arxiv_papers(
    plan: SearchQueryPlan,
    max_results: int = 20,
    request_interval_seconds: float = 2.0,
) -> tuple[RawPaper, ...]:
    """Query arXiv API with a polite delay, falling back to keyword-only search if empty."""
    interval = max(request_interval_seconds, 1.5)
    client = arxiv.Client(
        page_size=min(max_results, 50),
        delay_seconds=interval,
        num_retries=3,
    )
    search = arxiv.Search(
        query=plan.arxiv_query,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.SubmittedDate,
        sort_order=arxiv.SortOrder.Descending,
    )
    results = tuple(_to_raw_paper(res) for res in client.results(search))
    if results or not plan.keywords:
        return results

    # Fallback: search across all arXiv categories using keywords only
    kw_terms = tuple(
        f'all:"{k.strip()}"' if " " in k.strip() else f"all:{k.strip()}"
        for k in plan.keywords
        if k.strip()
    )
    kw_only_query = " OR ".join(kw_terms)
    fallback_search = arxiv.Search(
        query=kw_only_query,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.SubmittedDate,
        sort_order=arxiv.SortOrder.Descending,
    )
    return tuple(_to_raw_paper(res) for res in client.results(fallback_search))
