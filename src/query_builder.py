"""Translate Japanese natural-language queries into structured arXiv search plans."""

from __future__ import annotations

from google import genai
from google.genai import types
from pydantic import Field

from src.models import FrozenModel, SearchQueryPlan


class _GeminiKeywordPayload(FrozenModel):
    intent_summary_en: str = Field(
        description="Concise English summary of what the user wants to find."
    )
    keywords: tuple[str, ...] = Field(
        description="4 to 8 concise English technical terms or synonyms for arXiv search."
    )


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
        "You are an expert AI researcher. Convert the following Japanese research request "
        "into English technical search keywords suitable for querying arXiv.\n\n"
        f"Japanese request: {query_ja}\n"
        f"Target arXiv categories: {', '.join(categories)}\n\n"
        "Provide 4 to 8 high-recall English keywords or short phrases (e.g., synonyms, "
        "subfields, canonical terms) that capture this topic in AI/robotics literature."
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
    arxiv_query = build_arxiv_query_string(categories, payload.keywords)
    return SearchQueryPlan(
        original_query_ja=query_ja,
        intent_summary_en=payload.intent_summary_en,
        keywords=payload.keywords,
        categories=categories,
        arxiv_query=arxiv_query,
    )
