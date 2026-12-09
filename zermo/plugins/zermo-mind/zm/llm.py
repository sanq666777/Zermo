"""One-line model calls for zermo-mind through the official plugin LLM facade.

``agent.plugin_llm.PluginLlm`` runs on the user's active provider and model with no extra
config (plugin-llm-access.md: overrides are fail-closed, plain completions are allowed).
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_ID = "zermo-mind"
_llm: Any = None


def _facade() -> Any:
    global _llm
    if _llm is None:
        from agent.plugin_llm import PluginLlm

        _llm = PluginLlm(plugin_id=PLUGIN_ID)
    return _llm


def complete_text(*, messages: list[dict[str, Any]], purpose: str, temperature: float = 0.2,
                  max_tokens: int = 400) -> str:
    """The reply text, or "" on any failure (callers keep their fallback)."""
    try:
        result = _facade().complete(messages=messages, purpose=purpose, temperature=temperature,
                                    max_tokens=max_tokens)
        return str(getattr(result, "text", "") or "")
    except Exception as exc:
        logger.debug("[zermo-mind] llm call %s failed: %s", purpose, exc)
        return ""
