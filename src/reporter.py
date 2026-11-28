# ------------------------------------------------------------
# File: reporter.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Markdown report rendering and file output."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from src.models import EvaluatedPaper, SearchQueryPlan


def _format_paper_section(item: EvaluatedPaper) -> str:
    paper = item.filtered_paper.paper
    meta = item.filtered_paper.metadata
    decision = item.filtered_paper.decision
    ev = item.evaluation

    authors_str = ", ".join(paper.authors[:5])
    if len(paper.authors) > 5:
        authors_str += f" et al. ({len(paper.authors)} authors)"

    lines = [
        f"### {paper.title}",
        f"- **arXiv**: [{paper.arxiv_id}]({paper.entry_url}) ([PDF]({paper.pdf_url}))",
        f"- **公開日**: {paper.published_at.strftime('%Y-%m-%d')}",
        f"- **著者**: {authors_str}",
        f"- **スコア**: 関連度 `{ev.relevance_score}/10` / 新規性 `{ev.novelty_score}/10` / 妥当性 `{ev.rigor_score}/10`",
        f"- **定量フィルタ通過理由**: {', '.join(decision.reasons)}",
    ]
    if meta.venue:
        lines.append(f"- **採択会議 / 掲載先**: {meta.venue}")
    if meta.citation_count > 0:
        lines.append(f"- **被引用数**: {meta.citation_count}")
    if meta.code_urls:
        lines.append(f"- **実装リポジトリ**: {', '.join(meta.code_urls)}")

    lines.extend(
        [
            "",
            "#### 概要（日本語3行要約）",
            ev.summary_ja,
        ]
    )
    if ev.key_contributions:
        lines.append("")
        lines.append("#### 主な貢献ポイント")
        for point in ev.key_contributions:
            lines.append(f"- {point}")

    if item.deep_summary_ja:
        lines.extend(
            [
                "",
                "#### PDF全文 深掘りレビュー",
                item.deep_summary_ja,
            ]
        )

    lines.append("")
    return "\n".join(lines)


def render_markdown_report(
    plan: SearchQueryPlan,
    evaluated_papers: tuple[EvaluatedPaper, ...],
    total_collected: int,
    total_filtered: int,
    generated_at: datetime | None = None,
) -> str:
    """Pure function that renders pipeline results into a Markdown digest."""
    now = generated_at or datetime.now(timezone.utc)
    recommended = tuple(e for e in evaluated_papers if e.evaluation.is_recommended)
    others = tuple(e for e in evaluated_papers if not e.evaluation.is_recommended)

    sorted_rec = tuple(
        sorted(
            recommended,
            key=lambda e: (e.evaluation.relevance_score, e.evaluation.novelty_score),
            reverse=True,
        )
    )

    sections = [
        f"# HQPaper 論文収集レポート ({now.strftime('%Y-%m-%d %H:%M UTC')})",
        "",
        "## 検索条件",
        f"- **検索リクエスト（日本語）**: {plan.original_query_ja}",
        f"- **英語解釈**: {plan.intent_summary_en}",
        f"- **展開キーワード**: {', '.join(plan.keywords)}",
        f"- **対象カテゴリ**: {', '.join(plan.categories)}",
        f"- **arXiv クエリ**: `{plan.arxiv_query}`",
        "",
        "## パイプライン集計",
        f"- **一次収集 (Stage 1)**: {total_collected} 件",
        f"- **定量フィルタ通過 (Stage 2)**: {total_filtered} 件",
        f"- **精読推奨 (Stage 3)**: {len(sorted_rec)} 件",
        "",
        "---",
        "",
        "## 精読推奨論文",
    ]

    if sorted_rec:
        for item in sorted_rec:
            sections.append(_format_paper_section(item))
    else:
        sections.append("該当する精読推奨論文はありませんでした。\n")

    if others:
        sections.extend(["---", "", "## その他の評価済み論文"])
        for item in others:
            sections.append(_format_paper_section(item))

    return "\n".join(sections).rstrip() + "\n"


def write_markdown_report(
    report_dir: str | Path,
    content: str,
    generated_at: datetime | None = None,
) -> Path:
    """Write the rendered Markdown report to disk and return its path."""
    now = generated_at or datetime.now(timezone.utc)
    out_dir = Path(report_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"report_{now.strftime('%Y%m%d_%H%M%S')}.md"
    out_path.write_text(content, encoding="utf-8")
    return out_path
