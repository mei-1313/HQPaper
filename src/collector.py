# ------------------------------------------------------------
# File: collector.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Stage 1: Collect candidate papers from arXiv with rate-limit compliance."""

from __future__ import annotations

import asyncio
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
import arxiv
import httpx
import pyalex

from src.models import RawPaper, SearchQueryPlan

_ARXIV_ID_PREFIX_RE = re.compile(r"^(\d{4}\.\d{4,5})(?:v\d+)?(?:_|$)")


def collect_existing_arxiv_ids_in_dir(folder: str | Path | None) -> frozenset[str]:
    """Scan a folder for saved PDF files and extract their canonical arXiv IDs."""
    if not folder:
        return frozenset()
    dir_path = Path(folder)
    if not dir_path.exists() or not dir_path.is_dir():
        return frozenset()

    ids: set[str] = set()
    for pdf_file in dir_path.glob("*.pdf"):
        match = _ARXIV_ID_PREFIX_RE.match(pdf_file.stem)
        if match:
            ids.add(match.group(1))
    return frozenset(ids)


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

    # Fallback: drop category filter while preserving AND constraints if present
    from src.query_builder import build_arxiv_query_string

    kw_only_query = build_arxiv_query_string((), plan.keywords, plan.constraint_keywords)
    fallback_search = arxiv.Search(
        query=kw_only_query,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.SubmittedDate,
        sort_order=arxiv.SortOrder.Descending,
    )
    return tuple(_to_raw_paper(res) for res in client.results(fallback_search))


def reconstruct_abstract_from_inverted_index(
    inverted_index: dict[str, list[int]] | None,
) -> str:
    """Pure function reconstructing plain abstract text from OpenAlex inverted index."""
    if not inverted_index:
        return ""
    positioned: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        for pos in positions:
            positioned.append((pos, word))
    positioned.sort(key=lambda pair: pair[0])
    return " ".join(word for _, word in positioned)


def _extract_arxiv_or_openalex_id(work: dict) -> str:
    ids = work.get("ids") or {}
    doi = str(ids.get("doi") or "")
    if "arxiv." in doi.lower():
        return normalize_arxiv_id(doi.split("arxiv.")[-1])
    primary_loc = work.get("primary_location") or {}
    pdf_url = str(primary_loc.get("pdf_url") or "")
    if "arxiv.org/pdf/" in pdf_url:
        return normalize_arxiv_id(pdf_url)
    oa_id = str(work.get("id") or "").rstrip("/").split("/")[-1]
    return oa_id or "unknown"


def _openalex_work_to_raw_paper(work: dict) -> RawPaper:
    paper_id = _extract_arxiv_or_openalex_id(work)
    title = " ".join(str(work.get("title") or "").split())
    abstract = reconstruct_abstract_from_inverted_index(work.get("abstract_inverted_index"))
    if not abstract:
        abstract = title

    authorships = work.get("authorships") or []
    authors = tuple(
        str((a.get("author") or {}).get("display_name") or "").strip()
        for a in authorships
        if (a.get("author") or {}).get("display_name")
    )
    affiliations = tuple(
        dict.fromkeys(
            str(inst.get("display_name") or "").strip()
            for a in authorships
            for inst in (a.get("institutions") or [])
            if inst.get("display_name")
        )
    )

    pub_date_str = str(work.get("publication_date") or "")
    try:
        published_at = datetime.fromisoformat(pub_date_str).replace(tzinfo=timezone.utc)
    except ValueError:
        published_at = datetime.now(timezone.utc)

    primary_loc = work.get("primary_location") or {}
    best_oa = work.get("best_oa_location") or {}
    pdf_url = str(primary_loc.get("pdf_url") or best_oa.get("pdf_url") or "")
    entry_url = str(
        primary_loc.get("landing_page_url")
        or (work.get("ids") or {}).get("doi")
        or work.get("id")
        or ""
    )

    return RawPaper(
        arxiv_id=paper_id,
        title=title or paper_id,
        abstract=abstract,
        authors=authors,
        affiliations=affiliations,
        published_at=published_at,
        categories=plan_categories_from_work(work),
        pdf_url=pdf_url,
        entry_url=entry_url,
    )


def plan_categories_from_work(work: dict) -> tuple[str, ...]:
    primary_topic = work.get("primary_topic") or {}
    name = primary_topic.get("display_name")
    return (str(name),) if name else ()


def _resolve_openalex_institution_ids(
    names: tuple[str, ...],
    affiliation_type: str = "",
) -> tuple[str, ...]:
    """Resolve organization names into canonical OpenAlex institution IDs."""
    ids: list[str] = []
    for name in names:
        try:
            q = pyalex.Institutions().search(name)
            if affiliation_type:
                q = q.filter(type=affiliation_type)
            hits = q.sort(works_count="desc").get(per_page=1)
            for inst in hits:
                inst_id = str(inst.get("id") or "").rstrip("/").split("/")[-1]
                if inst_id:
                    ids.append(inst_id)
        except Exception:
            continue
    return tuple(dict.fromkeys(ids))


def collect_openalex_papers(
    plan: SearchQueryPlan,
    max_results: int = 10,
    openalex_email: str | None = None,
) -> tuple[RawPaper, ...]:
    """Query OpenAlex Works filtered by author affiliation country/type/names (OA preferred)."""
    if openalex_email:
        pyalex.config.email = openalex_email

    search_terms = " ".join(plan.keywords[:4]) or plan.intent_summary_en
    inst_filter: dict[str, str] = {}

    if plan.affiliation_names:
        inst_ids = _resolve_openalex_institution_ids(
            plan.affiliation_names, plan.affiliation_type
        )
        if inst_ids:
            inst_filter["id"] = "|".join(inst_ids)

    if not inst_filter:
        if plan.affiliation_country_code:
            inst_filter["country_code"] = plan.affiliation_country_code
        if plan.affiliation_type:
            inst_filter["type"] = plan.affiliation_type

    def _run_query(oa_only: bool) -> list[dict]:
        q = pyalex.Works().search(search_terms)
        if inst_filter:
            q = q.filter(authorships={"institutions": inst_filter})
        if oa_only:
            q = q.filter(open_access={"is_oa": True})
        return q.sort(publication_date="desc").get(per_page=min(max_results, 25))

    try:
        works = _run_query(oa_only=True)
        if not works:
            works = _run_query(oa_only=False)
        return tuple(_openalex_work_to_raw_paper(w) for w in works)
    except Exception:
        return ()


def check_pdf_accessible_sync(pdf_url: str) -> bool:
    """Return True if pdf_url responds with 2xx and appears to serve a downloadable PDF."""
    if not pdf_url:
        return False
    try:
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            resp = client.head(pdf_url)
            if resp.status_code == 405:
                resp = client.get(pdf_url, headers={"Range": "bytes=0-0"})
            if not (200 <= resp.status_code < 300):
                return False
            content_type = resp.headers.get("content-type", "").lower()
            if "text/html" in content_type:
                return False
            return True
    except Exception:
        return False


async def filter_accessible_pdf_papers(
    papers: tuple[RawPaper, ...],
    cancel_event: threading.Event | None = None,
) -> tuple[RawPaper, ...]:
    """Filter candidate papers to those whose PDF URL is directly downloadable."""
    if not papers:
        return ()
    sem = asyncio.Semaphore(3)

    async def _check_one(paper: RawPaper) -> RawPaper | None:
        if cancel_event is not None and cancel_event.is_set():
            return None
        async with sem:
            ok = await asyncio.to_thread(check_pdf_accessible_sync, paper.pdf_url)
            return paper if ok else None

    checked = await asyncio.gather(*(_check_one(p) for p in papers))
    return tuple(p for p in checked if p is not None)
