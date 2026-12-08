"""Zermo: when a turn must be reviewed for unfinished work, so it can cross into the next chat.

A new conversation starts with memory and a short digest of recent chats, nothing else. Work that
stops halfway ("restart the gateway, then open a new chat to verify", "I'll retry in a bit",
"log in and tell me") only survives if the post-turn review writes it into memory as an ``open``
entry, and it only stops pulling later chats back once the review removes it. The regular review
fires every N turns, which misses exactly these moments, so this decides — cheaply, without a model
call — when to review right away:

* the reply hands something back to the owner or defers work (checked on its ending, where a
  hand-off sits), or
* this is the first turn of a conversation while ``open`` entries exist, the turn most likely to
  pick one up and finish it.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Words that mark a hand-off or a deferral at the end of a reply. Matching only the ending keeps
# a long explanation that merely mentions "restart" in passing from triggering a review.
_HANDOFF_RE = re.compile(
    r"(新开(一个)?对话|重新开(一个)?对话|开个新对话|换(个|到|一个)?(新)?对话|新对话|重启(之?后|一下|完)|重开(应用|一下)|"
    r"(你|主人)?(确认|弄|搞|做|看|试)(好|完)(了|后|之后)?(再)?(告诉|回来|找|跟)我|"
    r"回来(告诉|跟|找)我|告诉我(结果|一声)|等你(确认|回来|的消息|测|试|看)|你(先)?去(试|测|看|登录|重启|确认|点)|"
    r"确认(一下)?后(我|再)|过一(会|阵|会儿)(我|再)|稍后(我|再)|下次(再|我)|待会(我|再)|"
    r"验证(一下)?(结果|是否|有没有)|你那边(试|测|看))"
)
_TAIL_CHARS = 400


def reply_hands_off(final_response: Any) -> bool:
    """True when the ending of the reply leaves something for the owner or for later."""
    if not isinstance(final_response, str) or not final_response.strip():
        return False
    return bool(_HANDOFF_RE.search(final_response[-_TAIL_CHARS:]))


def _has_open_entries(store: Any) -> bool:
    try:
        entries = store._entries_for("memory")
    except Exception:
        return False
    for entry in entries or []:
        try:
            if store._entry_kind_of(entry) == "open":
                return True
        except Exception:
            continue
    return False


# A crowded conversation is the one the owner is about to abandon for a fresh chat, often without
# a word of hand-off. While it stays crowded, refresh the task snapshot every few turns so the
# snapshot is already in memory whenever they switch.
CROWDED_CONTEXT_FRACTION = 0.35
CROWDED_TURNS = 20
SNAPSHOT_EVERY_TURNS = 4


def conversation_crowded(agent: Any) -> bool:
    """True when this conversation is long enough that the owner may move to a new chat."""
    turns = int(getattr(agent, "_user_turn_count", 0) or 0)
    if turns >= CROWDED_TURNS:
        return True
    compressor = getattr(agent, "context_compressor", None)
    try:
        used = int(getattr(compressor, "last_prompt_tokens", 0) or 0)
        window = int(getattr(compressor, "context_length", 0) or 0)
    except (TypeError, ValueError):
        return False
    return window > 0 and used >= window * CROWDED_CONTEXT_FRACTION


def _snapshot_due(agent: Any) -> bool:
    if not conversation_crowded(agent):
        return False
    turns = int(getattr(agent, "_user_turn_count", 0) or 0)
    last = int(getattr(agent, "_open_work_snapshot_turn", -SNAPSHOT_EVERY_TURNS) or 0)
    if turns - last < SNAPSHOT_EVERY_TURNS:
        return False
    agent._open_work_snapshot_turn = turns
    return True


def open_work_review_due(agent: Any, final_response: Any) -> bool:
    """Whether to run the memory review after this turn for unfinished work."""
    store = getattr(agent, "_memory_store", None)
    if store is None or "memory" not in (getattr(agent, "valid_tool_names", None) or ()):
        return False
    reason = ""
    if reply_hands_off(final_response):
        reason = "handoff"
    elif _snapshot_due(agent):
        reason = "crowded-snapshot"
    elif int(getattr(agent, "_user_turn_count", 0) or 0) <= 1 and _has_open_entries(store):
        reason = "first-turn-open"
    if reason:
        logger.info("[open-work] memory review due: %s (turn %s)", reason, getattr(agent, "_user_turn_count", "?"))
    return bool(reason)


__all__ = ["open_work_review_due", "reply_hands_off"]
