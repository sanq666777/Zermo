"""zermo-mind: Zermo's thinking layer on top of official Hermes, through public plugin APIs only.

Selected with ``memory.provider: zermo-mind`` in the profile's config.yaml. The built-in MEMORY.md /
USER.md keep working; this provider adds what official Hermes does not have (see
``zermo/merge/zermo-mind-design.md``). Every piece fails open: an error here must never break a turn.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from agent.memory_provider import MemoryProvider

logger = logging.getLogger(__name__)

PROVIDER_NAME = "zermo-mind"


class ZermoMindProvider(MemoryProvider):
    """One instance per agent; every path is bound from ``initialize(hermes_home=...)``."""

    def __init__(self) -> None:
        self._home: Optional[Path] = None
        self._data: Optional[Path] = None
        self._session_id = ""

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def is_available(self) -> bool:
        return True

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        home = kwargs.get("hermes_home")
        self._home = Path(home) if home else None
        self._data = (self._home / "zermo-mind") if self._home else None
        self._session_id = session_id or ""
        if self._data is not None:
            try:
                self._data.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning("zermo-mind: cannot create %s: %s", self._data, exc)
        logger.info("[zermo-mind] initialized home=%s session=%s", self._home, self._session_id[:12])

    def system_prompt_block(self) -> str:
        return ""

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        return ""

    def sync_turn(self, user_content: str, assistant_content: str, *, session_id: str = "",
                  messages: Optional[list] = None) -> None:
        return None

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return []

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> str:
        return '{"success": false, "error": "unknown tool"}'


def register(ctx) -> None:
    ctx.register_memory_provider(ZermoMindProvider())
