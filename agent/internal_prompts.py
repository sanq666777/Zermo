"""Prompts Hermes sends to itself (background review, heartbeats).

They are not the master's words: they must never count as stimuli for mood or 心光, or the
review prompt itself would light up salience and leak into the "现在" line.
"""

from __future__ import annotations

INTERNAL_PREFIXES = (
    "Review the conversation above",
    # The cron wrapper Hermes prepends to every scheduled job's prompt.
    "[IMPORTANT: You are running as a scheduled cron job",
)


def is_internal(text: str | None) -> bool:
    body = (text or "").lstrip()
    return any(body.startswith(prefix) for prefix in INTERNAL_PREFIXES)


__all__ = ["INTERNAL_PREFIXES", "is_internal"]
