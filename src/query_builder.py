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
        description="4 to 8 concise English technical terms, synonyms, and domain-specific proper nouns."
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


def build_arxiv_query_string(
    categories: tuple[str, ...],
    keywords: tuple[str, ...],
) -> str:
    """Pure function that constructs a valid arXiv API query string."""
    cat_part = " OR ".join(f"cat:{c.strip()}" for c in categories if c.strip())
    kw_terms = tuple(
        f'all:"{k.strip()}"' if " " in k.strip() else f"all:{k.strip()}"
        for k in keywords
        if k.strip()
    )
    kw_part = " OR ".join(kw_terms)

    if cat_part and kw_part:
        return f"({cat_part}) AND ({kw_part})"
    if cat_part:
        return f"({cat_part})"
    return f"({kw_part})" if kw_part else "cat:cs.AI"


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
        "2. Provide 4 to 8 English keywords or short phrases.\n"
        "3. CRITICAL: If the request contains specific regions, markets, or proper nouns "
        "(e.g., 日本株式市場 -> 'Japanese stock market', 'Tokyo Stock Exchange', 'Nikkei', 'TOPIX'), "
        "you MUST include those specific terms rather than only generic words."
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
    arxiv_query = build_arxiv_query_string(selected_categories, payload.keywords)
    return SearchQueryPlan(
        original_query_ja=query_ja,
        intent_summary_en=payload.intent_summary_en,
        keywords=payload.keywords,
        categories=selected_categories,
        arxiv_query=arxiv_query,
    )
