# ------------------------------------------------------------
# File: errors.py
# Created on Nov. 28, 2026 by mei_13
# Updated on Nov. 28, 2026 by mei_13
# Coded by: Gemini (Antigravity)
# ------------------------------------------------------------
"""Pure error formatting helpers for user-friendly Japanese messages."""

from __future__ import annotations

import asyncio


def _is_exception_named(exc: Exception, name: str) -> bool:
    """Return True if exc or any of its base classes matches the given class name."""
    return any(cls.__name__ == name for cls in type(exc).__mro__)


def _matches_any(text: str, patterns: tuple[str, ...]) -> bool:
    """Return True if any case-insensitive pattern appears in text."""
    lowered = text.lower()
    return any(pattern in lowered for pattern in patterns)


def format_friendly_error(exc: Exception) -> str:
    """Convert common pipeline and API exceptions into helpful Japanese messages."""
    if _is_exception_named(exc, "SearchCancelledError"):
        return "検索が中止されました。"

    message = str(exc).strip()

    if _matches_any(
        message,
        (
            "gemini_api_key",
            "api_key_invalid",
            "api key not valid",
            "invalid api key",
        ),
    ) or (
        _matches_any(message, ("401", "403", "unauthenticated", "permission_denied"))
        and _matches_any(message, ("gemini", "generativelanguage", "google"))
    ):
        return (
            "Gemini APIキーが未設定または無効です。"
            "右上の「APIキー設定」から正しい GEMINI_API_KEY を設定してください。"
        )

    if _matches_any(message, ("401", "403", "forbidden", "unauthorized")):
        return (
            "対象サイトのアクセス制限（403 Forbidden 等）により PDF を直接ダウンロードできませんでした。"
            "「論文ページを開く」または「ブラウザでPDFを開く」からご確認ください。"
        )

    if _matches_any(message, ("404", "not found")):
        return (
            "論文の PDF が arXiv 上に見つかりませんでした（404 Not Found）。"
            "取り下げられた論文、または PDF 未公開の可能性があります。"
        )

    if _matches_any(
        message,
        (
            "429",
            "resource_exhausted",
            "quota",
            "rate limit",
            "too many requests",
        ),
    ):
        return (
            "Gemini API の利用上限（レート制限 / クォータ）に達しました。"
            "しばらく待ってから再実行するか、高速モードや取得件数の削減をお試しください。"
        )

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)) or _matches_any(
        f"{type(exc).__name__} {message}",
        (
            "timeout",
            "timed out",
            "connecterror",
            "connection",
            "network",
            "name resolution",
            "temporary failure",
            "ssl",
            "502",
            "503",
            "504",
            "unavailable",
        ),
    ):
        return (
            "ネットワーク接続またはタイムアウトエラーが発生しました。"
            "インターネット接続をご確認のうえ、しばらくしてから再度お試しください。"
        )

    if message:
        return f"エラーが発生しました: {message}"
    return f"予期しないエラーが発生しました ({type(exc).__name__})。"
