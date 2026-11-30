"""Session-scoped known secrets: values a person typed into a password/token ask.

The model must not echo a credential back, but a pattern-based scrub cannot know an
arbitrary value like ``abc123``. When a user message names one (``抖音密码是 abc123``),
the value is recorded on THIS agent/session and masked with ``***`` at two exits:
the assistant reply (display and stored history, the same boundary that carries
``security.redact_secrets``) and the user row written to ``state.db``. Reads and the
live in-memory message sent to the model are untouched, and nothing is global.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

MASK = "***"

_SECRET_WORD = r"(?:密码|口令|password|passwd|pwd|密钥|密匙|secret|token|api[\s_-]?key|验证码)"
# A name, an optional copula, then the value itself: 4–128 non-whitespace characters.
_SECRET_MENTION_RE = re.compile(
    _SECRET_WORD + r"\s*(?:是|为|is|are|=|:|：)?\s*[\"'“”‘’]?"
    r"([^\s，。；、！？,;：]{4,128})",
    re.IGNORECASE,
)
_TRAILING_PUNCTUATION = "。，；、！？,;：."


def _text(value: Any) -> str:
    """Flatten a user message (string or multimodal list) to its text parts."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if not isinstance(text, str):
                    text = item.get("content")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return ""


def extract_secret_values(message: Any) -> list[str]:
    """Credential values the person just typed, in first-seen order."""
    found: list[str] = []
    for match in _SECRET_MENTION_RE.finditer(_text(message)):
        value = match.group(1).strip().strip("\"'“”‘’").rstrip(_TRAILING_PUNCTUATION)
        if value and value not in found:
            found.append(value)
    return found


def _state(agent: Any) -> dict[str, Any]:
    session_id = str(getattr(agent, "session_id", "") or "")
    state = getattr(agent, "_session_known_secrets", None)
    if not isinstance(state, dict) or state.get("session_id") != session_id:
        state = {"session_id": session_id, "values": []}
        try:
            setattr(agent, "_session_known_secrets", state)
        except Exception:  # a duck-typed agent without writable state keeps no session memory
            logger.debug("could not attach session secret state", exc_info=True)
    return state


def remember_secrets_from_turn(agent: Any, *messages: Any) -> list[str]:
    """Record values named in this turn's user messages; returns the newly added ones."""
    values = _state(agent).setdefault("values", [])
    added: list[str] = []
    for message in messages:
        if message is None:
            continue
        for value in extract_secret_values(message):
            if value not in values:
                values.append(value)
                added.append(value)
    return added


def known_secrets(agent: Any = None) -> list[str]:
    if agent is None:
        return []
    state = getattr(agent, "_session_known_secrets", None)
    if not isinstance(state, dict):
        return []
    if state.get("session_id") != str(getattr(agent, "session_id", "") or ""):
        return []
    values = state.get("values")
    return list(values) if isinstance(values, list) else []


def redact_known_secrets(text: Any, agent: Any = None) -> Any:
    """Replace every recorded secret with ``***``; non-strings come back unchanged."""
    if not isinstance(text, str) or not text:
        return text
    values = known_secrets(agent)
    if not values:
        return text
    # Longest first so a secret that contains another is masked as one piece.
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, MASK)
    return text


__all__ = [
    "MASK", "extract_secret_values", "known_secrets", "redact_known_secrets",
    "remember_secrets_from_turn",
]
