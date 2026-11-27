"""Translate Japanese natural-language queries into structured arXiv search plans."""

from __future__ import annotations

import re
from google import genai
from google.genai import types
from pydantic import Field

from src.models import FrozenModel, SearchQueryPlan

_ARXIV_CAT_PATTERN = re.compile(r"^[a-z\-]+(?:\.[A-Za-z\-]+)?$")


class _GeminiKeywordPayload(FrozenModel):
    intent_summary_en: str = Field(
        description="Concise English summary of what the user wants to find."
    )
    keywords: tuple[str, ...] = Field(
        description="4 to 8 concise English technical terms or synonyms for the core method/topic."
    )
    constraint_keywords: tuple[str, ...] = Field(
        default=(),
        description=(
            "Optional required topic/domain constraint terms (e.g., specific research subject like "
            "'Japan', 'Japanese stock market', 'Nikkei', 'TOPIX'). Do NOT put author affiliation/company constraints here."
        ),
    )
    affiliation_constraint: str = Field(
        default="",
        description=(
            "Optional author affiliation or organization constraint (e.g., 'Japanese company', "
            "'Toyota or Sony', 'Google DeepMind'). Leave empty if not specified."
        ),
    )
    categories: tuple[str, ...] = Field(
        default=("cs.AI",),
        description="1 to 3 most relevant arXiv category codes (e.g., cs.AI, cs.LG, cs.RO, q-fin.TR, q-fin.PM, stat.ML).",
    )


def sanitize_categories(
    suggested: tuple[str, ...],
    fallback: tuple[str, ...],
) -> tuple[str, ...]:
    """Pure function validating arXiv category codes with fallback."""
    valid = tuple(
        dict.fromkeys(
            c.strip() for c in suggested if c.strip() and _ARXIV_CAT_PATTERN.match(c.strip())
        )
    )
    return valid[:3] if valid else fallback


def _format_or_group(terms: tuple[str, ...]) -> str:
    formatted = tuple(
        f'all:"{t.strip()}"' if " " in t.strip() else f"all:{t.strip()}"
        for t in terms
        if t.strip()
    )
    return " OR ".join(formatted)


def build_arxiv_query_string(
    categories: tuple[str, ...],
    keywords: tuple[str, ...],
    constraint_keywords: tuple[str, ...] = (),
) -> str:
    """Pure function that constructs a valid arXiv API query string with optional AND constraints."""
    cat_part = " OR ".join(f"cat:{c.strip()}" for c in categories if c.strip())
    kw_part = _format_or_group(keywords)
    const_part = _format_or_group(constraint_keywords)

    clauses = [f"({part})" for part in (cat_part, kw_part, const_part) if part]
    return " AND ".join(clauses) if clauses else "cat:cs.AI"


def build_query_plan(
    query_ja: str,
    categories: tuple[str, ...],
    api_key: str,
    model_name: str = "gemini-3.5-flash-lite",
) -> SearchQueryPlan:
    """Use Gemini Structured Outputs to expand a Japanese query into an arXiv search plan."""
    client = genai.Client(api_key=api_key)
    prompt = (
        "You are an expert academic researcher. Convert the following Japanese research request "
        "into English technical search keywords and select the most relevant arXiv categories.\n\n"
        f"Japanese request: {query_ja}\n"
        f"Default fallback categories: {', '.join(categories)}\n\n"
        "Instructions:\n"
        "1. Select 1 to 3 most appropriate arXiv categories for the topic "
        "(e.g., cs.AI, cs.LG, cs.CV, cs.CL, cs.RO for AI/robotics; q-fin.TR, q-fin.PM, q-fin.ST, q-fin.CP for finance/markets; stat.ML for statistics).\n"
        "2. Put the core topic/method terms in `keywords` (4 to 8 English terms, e.g., 'candlestick', 'technical analysis', 'technical indicators').\n"
        "3. TOPIC CONSTRAINTS (`constraint_keywords`): If the research subject itself is about a specific market or domain "
        "(e.g., 日本株式市場での研究 -> 'Japan', 'Japanese stock market', 'Nikkei', 'TOPIX'), put those in `constraint_keywords`.\n"
        "4. AUTHOR/ORGANIZATION CONSTRAINTS (`affiliation_constraint`): If the user asks for papers PUBLISHED BY a specific type of company, "
        "country's organizations, or institution (e.g., 日本企業の論文, Googleの論文), do NOT put 'Japan' or company names in `constraint_keywords` "
        "(because arXiv abstracts rarely mention author affiliations). Instead, describe the requirement in `affiliation_constraint` (e.g., 'Japanese company / corporation')."
    )
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=_GeminiKeywordPayload,
            temperature=0.2,
        ),
    )
    payload = _GeminiKeywordPayload.model_validate_json(response.text)
    selected_categories = sanitize_categories(payload.categories, categories)
    arxiv_query = build_arxiv_query_string(
        selected_categories, payload.keywords, payload.constraint_keywords
    )
    return SearchQueryPlan(
        original_query_ja=query_ja,
        intent_summary_en=payload.intent_summary_en,
        keywords=payload.keywords,
        constraint_keywords=payload.constraint_keywords,
        affiliation_constraint=payload.affiliation_constraint.strip(),
        categories=selected_categories,
        arxiv_query=arxiv_query,
    )
