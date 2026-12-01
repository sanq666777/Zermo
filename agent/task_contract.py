"""任务合同：把长任务的目标和完成标准钉在 agent 上，直到交付或换话题。

触发（纯代码）：
- 用户消息里有「做 / 改 / 修 / 实现 / 搭」加对象；
- 或一轮里工具调用超过 5 次。

用法：
- 合同写进每轮召回块（``recall_text``，不进 stable 层）；
- 上下文压缩时由 ``summary_block`` 交给官方压缩的 memory_context 保留；
- 交付闸门 RED 时把完成标准一起交给模型（``criteria_text``）。

结束：交付闸门 GREEN（交付）或连续 2 轮没有相关工具调用（换话题）。
每次开/关都记 ``[task-contract] open/close goal=...``。
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

_TOOL_CALL_THRESHOLD = 5
_MAX_GOAL_CHARS = 120
_MAX_CRITERIA_ITEMS = 3

# 做/改/修/实现/搭 + 至少两个字的对象（「改天」「改进」这类单字对象不会命中）。
_TASK_VERB_RE = re.compile(
    r"(?:帮我|给我|请|你)?(?:做|改|修|实现|搭建|搭)(?!天|日)(?:一下|一个|个|下|成|好|出)?"
    r"\s*([^\s，。！？,.!?；;]{2,})"
)
# 完成标准：直到 / 要 / 确保 后面的子句（避开「需要」「重要」「不要」）。
_CRITERIA_RE = re.compile(r"(?:直到|(?<!需)(?<!重)(?<!不)要|确保)([^。！？；;\n]{1,60})")


def _short(text: str, limit: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _memory_ready(agent: Any) -> bool:
    """合同搭在召回块上；没有记忆存储的 agent（skip_memory / 托管）不建合同。"""
    return getattr(agent, "_memory_store", None) is not None


def _internal(agent: Any, text: str) -> bool:
    try:
        from agent.internal_prompts import is_internal

        if is_internal(text):
            return True
    except Exception:
        pass
    return bool(getattr(agent, "_persist_disabled", False))


def has_task_shape(text: str) -> bool:
    """用户这句话是不是「动词 + 对象」的任务式要求。"""
    text = str(text or "").strip()
    if len(text) < 4:
        return False
    return _TASK_VERB_RE.search(text) is not None


def extract_criteria(text: str) -> str:
    clauses: list[str] = []
    for match in _CRITERIA_RE.finditer(str(text or "")):
        clause = " ".join(match.group(1).split()).strip(" ，,、")
        if clause and clause not in clauses:
            clauses.append(clause)
        if len(clauses) >= _MAX_CRITERIA_ITEMS:
            break
    return "；".join(clauses)


def _open(agent: Any, goal: str, criteria: str, source: str) -> None:
    goal = _short(goal, _MAX_GOAL_CHARS)
    agent._task_contract = {
        "goal": goal,
        "criteria": criteria,
        "source": source,
        "idle_turns": 0,
    }
    logger.info("[task-contract] open goal=%s source=%s criteria=%s", goal, source, criteria or "-")


def current(agent: Any) -> dict[str, Any] | None:
    contract = getattr(agent, "_task_contract", None)
    return contract if isinstance(contract, dict) and contract.get("goal") else None


def maybe_open_from_user(agent: Any, text: str) -> None:
    """回合开始：用户原话是任务式要求就开合同。"""
    if current(agent) is not None or not _memory_ready(agent):
        return
    text = str(text or "").strip()
    if not text or _internal(agent, text) or not has_task_shape(text):
        return
    _open(agent, text, extract_criteria(text), source="user")


def maybe_open_from_tools(agent: Any) -> None:
    """一轮工具调用超过 5 次：按用户原话补开合同。"""
    if current(agent) is not None or not _memory_ready(agent):
        return
    if int(getattr(agent, "_turn_tool_calls", 0) or 0) <= _TOOL_CALL_THRESHOLD:
        return
    goal = str(getattr(agent, "_turn_user_text", "") or "")
    if not goal or _internal(agent, goal):
        return
    _open(agent, goal, extract_criteria(goal), source="tools")


def criteria_text(agent: Any) -> str:
    contract = current(agent)
    return str(contract.get("criteria") or "") if contract else ""


def recall_text(agent: Any) -> str:
    """每轮召回块里的一行；没有合同返回空串。"""
    contract = current(agent)
    if contract is None:
        return ""
    parts = [f"任务合同：目标「{contract['goal']}」"]
    if contract.get("criteria"):
        parts.append(f"完成标准：{contract['criteria']}")
    parts.append("（还没交付）")
    return "；".join(parts)


def summary_block(agent: Any) -> str:
    """压缩摘要的 memory_context 里保留合同原文。"""
    contract = current(agent)
    if contract is None:
        return ""
    lines = ["## 任务合同（压缩时必须保留）", f"目标：{contract['goal']}"]
    if contract.get("criteria"):
        lines.append(f"完成标准：{contract['criteria']}")
    return "\n".join(lines)


def close_contract(agent: Any, *, reason: str) -> None:
    contract = current(agent)
    if contract is None:
        return
    agent._task_contract = None
    logger.info("[task-contract] close reason=%s goal=%s", reason, contract["goal"])


def note_turn_end(agent: Any) -> None:
    """回合结束：连续 2 轮没有相关工具调用就按换话题关闭。"""
    contract = current(agent)
    if contract is None:
        return
    if getattr(agent, "_turn_had_related_call", False):
        contract["idle_turns"] = 0
        return
    contract["idle_turns"] = int(contract.get("idle_turns", 0) or 0) + 1
    if contract["idle_turns"] >= 2:
        close_contract(agent, reason="idle")


__all__ = [
    "close_contract", "criteria_text", "current", "extract_criteria", "has_task_shape",
    "maybe_open_from_tools", "maybe_open_from_user", "note_turn_end", "recall_text", "summary_block",
]
