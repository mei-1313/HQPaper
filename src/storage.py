# ------------------------------------------------------------
# File: storage.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""SQLite persistence layer for deduplication and evaluation history."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from src.models import EvaluatedPaper


def init_db(db_path: str | Path) -> None:
    """Initialize SQLite schema if it does not already exist."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_papers (
                arxiv_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                published_at TEXT NOT NULL,
                filter_passed INTEGER NOT NULL,
                relevance_score INTEGER,
                novelty_score INTEGER,
                rigor_score INTEGER,
                is_recommended INTEGER,
                payload_json TEXT NOT NULL,
                processed_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query_ja TEXT NOT NULL,
                searched_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def fetch_seen_ids(db_path: str | Path) -> frozenset[str]:
    """Return an immutable set of arXiv IDs already recorded in the database."""
    path = Path(db_path)
    if not path.exists():
        return frozenset()
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT arxiv_id FROM processed_papers").fetchall()
    return frozenset(row[0] for row in rows)


def save_evaluated_paper(db_path: str | Path, item: EvaluatedPaper) -> None:
    """Persist an evaluated paper record into SQLite."""
    init_db(db_path)
    paper = item.filtered_paper.paper
    ev = item.evaluation
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO processed_papers (
                arxiv_id, title, published_at, filter_passed,
                relevance_score, novelty_score, rigor_score,
                is_recommended, payload_json, processed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                paper.arxiv_id,
                paper.title,
                paper.published_at.isoformat(),
                int(item.filtered_paper.decision.passed),
                ev.relevance_score,
                ev.novelty_score,
                ev.rigor_score,
                int(ev.is_recommended),
                item.model_dump_json(),
                now_iso,
            ),
        )
        conn.commit()


def load_recent_recommendations(
    db_path: str | Path, limit: int = 20
) -> tuple[dict[str, object], ...]:
    """Load recent recommended paper summaries from SQLite."""
    path = Path(db_path)
    if not path.exists():
        return ()
    with sqlite3.connect(path) as conn:
        rows = conn.execute(
            """
            SELECT payload_json FROM processed_papers
            WHERE is_recommended = 1
            ORDER BY processed_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return tuple(json.loads(row[0]) for row in rows)


def save_search_history(db_path: str | Path, query_ja: str) -> None:
    """Persist a non-empty search query into the search history table."""
    cleaned = query_ja.strip()
    if not cleaned:
        return
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO search_history (query_ja, searched_at) VALUES (?, ?)",
            (cleaned, now_iso),
        )
        conn.commit()


def load_recent_queries(db_path: str | Path, limit: int = 15) -> tuple[str, ...]:
    """Load recent unique search queries ordered from most recent to oldest."""
    path = Path(db_path)
    if not path.exists() or limit <= 0:
        return ()
    with sqlite3.connect(path) as conn:
        rows = conn.execute(
            """
            SELECT query_ja FROM search_history
            GROUP BY query_ja
            ORDER BY MAX(id) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return tuple(row[0] for row in rows)
