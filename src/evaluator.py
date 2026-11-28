# ------------------------------------------------------------
# File: evaluator.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Stage 3: Qualitative evaluation and PDF deep-dive via Gemini API."""

from __future__ import annotations

import asyncio
import io
import re
from collections.abc import Callable
from pathlib import Path
import httpx
from google import genai
from google.genai import types
from pypdf import PdfReader
from tenacity import retry, stop_after_attempt, wait_exponential

from src.models import (
    EvaluatedPaper,
    EvaluationConfig,
    FilteredPaper,
    FrozenModel,
    PaperEvaluation,
    SearchQueryPlan,
)
from pydantic import Field


class _CompactEvaluation(FrozenModel):
    relevance_score: int = Field(ge=1, le=10)
    novelty_score: int = Field(ge=1, le=10)
    rigor_score: int = Field(ge=1, le=10)
    affiliations_summary: str = Field(
        default="",
        description="Short comma-separated organization/company names of the authors if known, else empty.",
    )
    is_recommended: bool


def extract_first_page_header(pdf_bytes: bytes, max_chars: int = 2500) -> str:
    """Extract author/affiliation header text from the first page of a PDF."""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if not reader.pages:
            return ""
        text = (reader.pages[0].extract_text() or "").strip()
        return text[:max_chars]
    except Exception:
        return ""


def _build_abstract_prompt(
    item: FilteredPaper,
    plan: SearchQueryPlan,
    header_text: str = "",
) -> str:
    paper = item.paper
    reasons = ", ".join(item.decision.reasons)
    aff_block = ""
    if paper.affiliations:
        aff_block += f"Author affiliations (OpenAlex): {', '.join(paper.affiliations)}\n"
    if header_text:
        aff_block += f"First-page author/affiliation header:\n{header_text}\n\n"
    elif aff_block:
        aff_block += "\n"
    aff_rule = ""
    if plan.affiliation_constraint:
        aff_rule = (
            f"- AUTHOR/ORGANIZATION CONSTRAINT ({plan.affiliation_constraint}): Check the author/affiliation header "
            "and metadata. If the authors do NOT belong to an organization matching this constraint, "
            "you MUST set `relevance_score` <= 3 and `is_recommended = False`.\n"
        )
    return (
        "You are an expert AI researcher reviewing an arXiv preprint.\n"
        f"User's research request (Japanese): {plan.original_query_ja}\n"
        f"Research intent (English): {plan.intent_summary_en}\n\n"
        f"Title: {paper.title}\n"
        f"Authors: {', '.join(paper.authors)}\n"
        f"Quantitative filter notes: {reasons}\n"
        f"{aff_block}"
        f"Abstract:\n{paper.abstract}\n\n"
        "Evaluate relevance to the user's request, novelty, and methodological rigor (1-10).\n"
        "STRICT RELEVANCE RULE:\n"
        "- If the user's request specifies a particular market, region, language, or target domain "
        "(e.g., Japanese stock market), papers that do NOT directly address or apply to that specific target "
        "MUST receive a low `relevance_score` (<= 4) and `is_recommended = False`.\n"
        f"{aff_rule}"
        "When scoring `rigor_score`, also assess academic writing quality and objectivity:\n"
        "- Check for appropriate hedging (e.g., 'suggest', 'indicate' rather than unsupported overclaims like 'proves').\n"
        "- Penalize subjective hype or vague quantifiers (e.g., 'very', 'dramatically', 'a lot of') lacking quantitative backing.\n"
        "- Check logical clarity, precise terminology, and whether claims match the stated evidence.\n\n"
        "Return numeric scores, `affiliations_summary` (short organization/company names if visible, else ''), and `is_recommended`."
    )


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=2, max=10))
def _evaluate_abstract_sync(
    client: genai.Client,
    model_name: str,
    item: FilteredPaper,
    plan: SearchQueryPlan,
    header_text: str = "",
) -> PaperEvaluation:
    prompt = _build_abstract_prompt(item, plan, header_text=header_text)
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=_CompactEvaluation,
            temperature=0.2,
        ),
    )
    compact = _CompactEvaluation.model_validate_json(response.text)
    return PaperEvaluation(
        relevance_score=compact.relevance_score,
        novelty_score=compact.novelty_score,
        rigor_score=compact.rigor_score,
        affiliations_summary=compact.affiliations_summary.strip(),
        is_recommended=compact.is_recommended,
    )


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=2, max=10))
def _download_pdf_sync(pdf_url: str, dest_path: Path) -> bytes:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists():
        return dest_path.read_bytes()
    with httpx.Client(timeout=60.0, follow_redirects=True) as http_client:
        resp = http_client.get(pdf_url)
        resp.raise_for_status()
        dest_path.write_bytes(resp.content)
        return resp.content


_INTRO_START_RE = re.compile(
    r"(?im)^(?:\s*(?:1|I)\.?\s+)?introduction\b"
)
_NEXT_SECTION_RE = re.compile(
    r"(?im)^\s*(?:(?:2|II)\.?\s+[A-Z]|related\s+work\b|background\b|preliminaries\b|method(?:ology)?\b|approach\b)"
)


def extract_introduction_text(full_text: str, max_chars: int = 12000) -> str:
    """Pure function extracting the Introduction section from extracted PDF text."""
    cleaned = full_text.strip()
    if not cleaned:
        return ""

    start_match = _INTRO_START_RE.search(cleaned)
    if not start_match:
        return cleaned[:max_chars]

    after_intro = cleaned[start_match.start() :]
    # Search for the next section heading after the Introduction header line
    search_offset = start_match.end() - start_match.start()
    next_match = _NEXT_SECTION_RE.search(after_intro, pos=search_offset)
    if next_match:
        section = after_intro[: next_match.start()].strip()
    else:
        section = after_intro[:max_chars].strip()
    return section[:max_chars]


def extract_pdf_text_sync(pdf_bytes: bytes, max_pages: int = 5) -> str:
    """Extract plain text from the first max_pages of a PDF byte buffer."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = reader.pages[:max_pages]
    return "\n".join((page.extract_text() or "") for page in pages)


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=2, max=10))
def _review_introduction_sync(
    client: genai.Client,
    model_name: str,
    intro_text: str,
    item: FilteredPaper,
    plan: SearchQueryPlan,
) -> str:
    prompt = (
        "Read the Introduction section extracted from an arXiv paper and produce a concise review in Japanese.\n"
        f"User's research interest: {plan.original_query_ja}\n"
        f"Paper title: {item.paper.title}\n\n"
        f"Introduction text:\n{intro_text}\n\n"
        "Cover the following points clearly in Markdown bullet points:\n"
        "1. 解決しようとしている課題と既存研究の限界\n"
        "2. 提案手法の概要と主な貢献ポイント\n"
        "3. 学術的記述の厳密性・注意点（過剰な断定や主観的誇張、曖昧な表現の有無）\n"
        "4. 精読すべきポイント（以降の章で確認すべき点）"
    )
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0.2),
    )
    return (response.text or "").strip()


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1.5, min=2, max=10))
def _deep_review_pdf_sync(
    client: genai.Client,
    model_name: str,
    pdf_bytes: bytes,
    item: FilteredPaper,
    plan: SearchQueryPlan,
) -> str:
    prompt = (
        "Read the attached full paper PDF and produce a structured deep-dive review in Japanese.\n"
        f"User's research interest: {plan.original_query_ja}\n"
        f"Paper title: {item.paper.title}\n\n"
        "Cover the following points clearly in Markdown bullet points:\n"
        "1. 解決しようとしている課題と既存手法の限界\n"
        "2. 提案手法のアーキテクチャ・数式・アルゴリズムの要点\n"
        "3. 実験設定・評価指標・ベースラインとの比較結果\n"
        "4. 限界点・注意点（再現性・前提条件・学術的記述の厳密性：根拠を上回る過剰な断定や主観的誇張、曖昧な時間/頻度表現の有無を含む）\n"
        "5. 実務・研究への応用可能性"
    )
    response = client.models.generate_content(
        model=model_name,
        contents=[
            types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
            prompt,
        ],
        config=types.GenerateContentConfig(temperature=0.2),
    )
    return (response.text or "").strip()


async def evaluate_papers(
    filtered_papers: tuple[FilteredPaper, ...],
    plan: SearchQueryPlan,
    api_key: str,
    eval_config: EvaluationConfig,
    abstract_model: str = "gemini-3.5-flash-lite",
    pdf_model: str = "gemini-3.5-flash-lite",
    pdf_dir: str | Path = "data/pdfs",
    request_interval_seconds: float = 2.0,
    progress_callback: Callable[[int, str], None] | None = None,
) -> tuple[EvaluatedPaper, ...]:
    """Evaluate passed papers with Gemini Flash, then deep-review top picks with Pro."""
    client = genai.Client(api_key=api_key)
    interval = max(request_interval_seconds, 1.5)
    passed_items = tuple(item for item in filtered_papers if item.decision.passed)
    total_passed = len(passed_items)

    evaluated: list[EvaluatedPaper | None] = [None] * total_passed
    sem = asyncio.Semaphore(2)
    completed = 0

    async def _eval_one(idx: int, item: FilteredPaper) -> None:
        nonlocal completed
        async with sem:
            if idx > 0:
                await asyncio.sleep(interval)
            header_text = ""
            if plan.affiliation_constraint and not item.paper.affiliations and item.paper.pdf_url:
                try:
                    dest = Path(pdf_dir) / f"{item.paper.arxiv_id}.pdf"
                    pdf_bytes = await asyncio.to_thread(
                        _download_pdf_sync, item.paper.pdf_url, dest
                    )
                    header_text = extract_first_page_header(pdf_bytes)
                except Exception:
                    header_text = ""
            ev = await asyncio.to_thread(
                _evaluate_abstract_sync, client, abstract_model, item, plan, header_text
            )
            evaluated[idx] = EvaluatedPaper(filtered_paper=item, evaluation=ev)
            completed += 1
            if progress_callback and total_passed > 0:
                pct = 55 + int((completed / total_passed) * 25)
                progress_callback(pct, f"Gemini で一次評価中 ({completed}/{total_passed}件)...")

    await asyncio.gather(*(_eval_one(i, item) for i, item in enumerate(passed_items)))
    evaluated_list = [e for e in evaluated if e is not None]

    if eval_config.review_mode == "abstract_only" or eval_config.max_pdf_reviews <= 0:
        return tuple(evaluated_list)

    # Select top candidates for Introduction or full PDF review
    pdf_candidates = sorted(
        (
            e
            for e in evaluated_list
            if e.evaluation.is_recommended
            and e.evaluation.relevance_score >= eval_config.min_relevance_for_pdf
            and e.filtered_paper.paper.pdf_url
        ),
        key=lambda e: (e.evaluation.relevance_score, e.evaluation.novelty_score),
        reverse=True,
    )[: eval_config.max_pdf_reviews]
    deep_ids = {c.filtered_paper.paper.arxiv_id for c in pdf_candidates}
    total_deep = len(deep_ids)
    deep_done = 0

    final_results: list[EvaluatedPaper] = []
    for item in evaluated_list:
        arxiv_id = item.filtered_paper.paper.arxiv_id
        if arxiv_id not in deep_ids:
            final_results.append(item)
            continue
        if progress_callback and total_deep > 0:
            pct = 80 + int((deep_done / total_deep) * 18)
            mode_label = "Introduction" if eval_config.review_mode == "introduction_only" else "PDF全文"
            progress_callback(pct, f"{mode_label}レビュー中 ({deep_done + 1}/{total_deep}件)...")
        deep_done += 1
        await asyncio.sleep(interval)
        dest = Path(pdf_dir) / f"{arxiv_id}.pdf"
        pdf_bytes = await asyncio.to_thread(
            _download_pdf_sync, item.filtered_paper.paper.pdf_url, dest
        )
        await asyncio.sleep(interval)
        if eval_config.review_mode == "introduction_only":
            raw_text = await asyncio.to_thread(extract_pdf_text_sync, pdf_bytes)
            intro_text = extract_introduction_text(raw_text)
            deep_summary = await asyncio.to_thread(
                _review_introduction_sync,
                client,
                pdf_model,
                intro_text,
                item.filtered_paper,
                plan,
            )
        else:
            deep_summary = await asyncio.to_thread(
                _deep_review_pdf_sync,
                client,
                pdf_model,
                pdf_bytes,
                item.filtered_paper,
                plan,
            )
        final_results.append(item.model_copy(update={"deep_summary_ja": deep_summary}))

    return tuple(final_results)
