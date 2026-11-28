# ------------------------------------------------------------
# File: models.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Immutable data models for the HQPaper pipeline."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class FrozenModel(BaseModel):
    """Base immutable model enforcing functional data flow."""

    model_config = ConfigDict(frozen=True)


class ModelsConfig(FrozenModel):
    query_builder: str = "gemini-3.5-flash-lite"
    abstract_evaluator: str = "gemini-3.5-flash-lite"
    pdf_evaluator: str = "gemini-3.5-flash-lite"


class FilterConfig(FrozenModel):
    min_h_index: int = 10
    min_citations_per_year: int = 5
    top_venues: tuple[str, ...] = ()
    top_institutions: tuple[str, ...] = ()
    allow_cold_start_bypass: bool = True


class EvaluationConfig(FrozenModel):
    review_mode: Literal["abstract_only", "introduction_only", "full_pdf"] = "introduction_only"
    min_relevance_for_pdf: int = 7
    min_relevance_to_show: int = 6
    max_pdf_reviews: int = 3


class PathsConfig(FrozenModel):
    db_path: str = "data/papers.db"
    pdf_dir: str = "data/pdfs"
    report_dir: str = "reports"
    export_dir: str = ""


class AppConfig(FrozenModel):
    default_query: str = "フィジカルAIに関する論文"
    categories: tuple[str, ...] = ("cs.AI",)
    max_results: int = 20
    request_interval_seconds: float = 2.0
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    filter: FilterConfig = Field(default_factory=FilterConfig)
    evaluation: EvaluationConfig = Field(default_factory=EvaluationConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)


class EnvSecrets(FrozenModel):
    gemini_api_key: str | None = None
    s2_api_key: str | None = None
    openalex_email: str | None = None


class SearchQueryPlan(FrozenModel):
    """Structured search plan generated from a Japanese natural-language prompt."""

    original_query_ja: str
    intent_summary_en: str = Field(
        description="Concise English description of the user's research intent."
    )
    keywords: tuple[str, ...] = Field(
        description="English technical keywords and synonyms for arXiv search."
    )
    constraint_keywords: tuple[str, ...] = Field(
        default=(),
        description="Required constraint keywords (e.g., region, specific market, target entity) AND-ed with main keywords.",
    )
    affiliation_constraint: str = Field(
        default="",
        description="Optional author affiliation/organization constraint (e.g., 'Japanese company', 'Google').",
    )
    affiliation_country_code: str = Field(
        default="",
        description="Optional ISO 2-letter country code for author affiliations (e.g., 'JP', 'US').",
    )
    affiliation_type: str = Field(
        default="",
        description="Optional OpenAlex institution type (e.g., 'company', 'education').",
    )
    affiliation_names: tuple[str, ...] = Field(
        default=(),
        description="Optional list of specific organization/company names (e.g., ('Google', 'Apple', 'Meta')).",
    )
    categories: tuple[str, ...] = Field(
        default=("cs.AI",),
        description="Target arXiv category codes.",
    )
    arxiv_query: str = Field(
        description="Executable arXiv API query string combining categories and keywords."
    )


class RawPaper(FrozenModel):
    arxiv_id: str
    title: str
    abstract: str
    authors: tuple[str, ...]
    affiliations: tuple[str, ...] = ()
    published_at: datetime
    categories: tuple[str, ...]
    pdf_url: str
    entry_url: str


class AuthorMetrics(FrozenModel):
    name: str
    h_index: int | None = None
    affiliations: tuple[str, ...] = ()


class PaperMetadata(FrozenModel):
    citation_count: int = 0
    venue: str | None = None
    author_metrics: tuple[AuthorMetrics, ...] = ()
    has_code_url: bool = False
    code_urls: tuple[str, ...] = ()


class FilterDecision(FrozenModel):
    passed: bool
    reasons: tuple[str, ...] = ()
    is_cold_start_bypass: bool = False


class FilteredPaper(FrozenModel):
    paper: RawPaper
    metadata: PaperMetadata
    decision: FilterDecision


class PaperEvaluation(FrozenModel):
    relevance_score: int = Field(ge=1, le=10)
    novelty_score: int = Field(ge=1, le=10)
    rigor_score: int = Field(ge=1, le=10)
    affiliations_summary: str = Field(
        default="",
        description="Short summary of author organizations/affiliations if known.",
    )
    summary_ja: str = Field(default="", description="Optional summary in Japanese.")
    key_contributions: tuple[str, ...] = Field(default=())
    is_recommended: bool


class EvaluatedPaper(FrozenModel):
    filtered_paper: FilteredPaper
    evaluation: PaperEvaluation
    deep_summary_ja: str | None = None
