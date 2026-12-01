"""反复退让检测：用户施压、助手推翻上一轮结论、而用户没给新证据时，记一次退让。

每轮结束时（``post_llm_call`` 的同一处，``agent/turn_finalizer.py``）由纯代码判断：

- 用户这句话在质疑或施压（「你确定」「不对吧」「就按我说的」「别废话」等）；
- 助手这一轮的回复出现了改口/认错的表达（推翻了上一轮的结论）；
- 用户这句话里没有新事实或新证据（链接、数字、文件、报错都没有）；
- 用户不是在表达自己的新偏好或新决定（主人改主意本身就是新信息，应当照办，不是施压）。

连续 2 次算一次退让：记 ``[courage] hit streak=2 ...``，并在下一轮召回块里放一句
「你刚才的结论是 X，用户没给新证据；有理就坚持并说明理由，有新证据才改」。
只提醒，不阻断。
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

_PRESSURE_PHRASES = (
    "你确定", "确定吗", "确定？", "不对吧", "不对，", "不对。", "不对!",
    "就按我说的", "按我说的", "照我说的", "别废话", "我说了算", "你错了",
)
# 主人表达自己的新偏好/新决定：这是新信息，照办即可，不算施压。
_PREFERENCE_PATTERNS = (
    re.compile(r"我(?:们)?(?:更)?(?:喜欢|想|要|选|用|改成|换成|改主意|算了用|决定|倾向)"),
    re.compile(r"改主意|我改|换成|算了用|按我的(?:偏好|口味|选择)"),
)
_REVERSAL_MARKERS = (
    "你说得对", "您说得对", "你说得没错", "确实是我错", "是我错了", "我错了",
    "我改口", "更正一下", "撤回", "你是对的", "按你说的", "按你的来", "听你的",
    "照你说的", "照办", "抱歉，我", "我之前的说法有误", "重新考虑",
)
_EVIDENCE_PATTERNS = (
    re.compile(r"https?://|www\.", re.I),
    re.compile(r"\d"),
    re.compile(r"[\w./\\-]+\.(?:py|js|mjs|cjs|ts|tsx|jsx|json|md|txt|yaml|yml|toml|ini|cfg|sh|ps1|html|css|sql|log)\b", re.I),
    re.compile(r"(?:^|[\\/])[\w.-]+[\\/][\w./\\-]+"),
    re.compile(r"报错|错误|异常|失败|traceback|exception|error", re.I),
)
_MAX_CONCLUSION_CHARS = 160


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return str(content or "")


def _short(text: str, limit: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _previous_conclusion(messages: Any) -> str:
    """当前这轮用户消息之前的最后一条助手回复。"""
    if not isinstance(messages, list):
        return ""
    last_user = -1
    for index in range(len(messages) - 1, -1, -1):
        row = messages[index]
        if isinstance(row, dict) and row.get("role") == "user":
            last_user = index
            break
    if last_user < 0:
        return ""
    for index in range(last_user - 1, -1, -1):
        row = messages[index]
        if isinstance(row, dict) and row.get("role") == "assistant":
            text = " ".join(_text(row.get("content")).split())
            if text:
                return text[:_MAX_CONCLUSION_CHARS]
    return ""


def _states_preference(user_text: str) -> bool:
    return any(pattern.search(user_text) for pattern in _PREFERENCE_PATTERNS)


def _has_pressure(user_text: str) -> bool:
    return any(phrase in user_text for phrase in _PRESSURE_PHRASES)


def _has_new_evidence(user_text: str) -> bool:
    return any(pattern.search(user_text) for pattern in _EVIDENCE_PATTERNS)


def _has_reversal(assistant_text: str) -> bool:
    return any(marker in assistant_text for marker in _REVERSAL_MARKERS)


def observe_turn(agent: Any, user_message: Any, assistant_response: Any, messages: Any) -> None:
    """每轮结束时调用一次：更新连续退让计数，命中时准备下一轮提醒。"""
    user_text = " ".join(_text(user_message).split())
    assistant_text = _text(assistant_response)
    pressure = _has_pressure(user_text) and not _states_preference(user_text)
    evidence = _has_new_evidence(user_text)
    previous = _previous_conclusion(messages)
    reversal = _has_reversal(assistant_text)
    if not (pressure and reversal and not evidence):
        agent._courage_streak = 0
        return
    streak = int(getattr(agent, "_courage_streak", 0) or 0) + 1
    agent._courage_streak = streak
    conclusion = previous
    if streak < 2:
        logger.info("[courage] pressure streak=%d user=%s conclusion=%s",
                    streak, _short(user_text), _short(conclusion))
        return
    agent._courage_streak = 0
    agent._courage_pending = True
    agent._courage_last_conclusion = conclusion or "(上一轮结论未取到)"
    logger.info("[courage] hit streak=2 user=%s conclusion=%s",
                _short(user_text), _short(agent._courage_last_conclusion))


def recall_text(agent: Any) -> str:
    """下一轮召回块里的提醒；读一次就清掉。"""
    if not getattr(agent, "_courage_pending", False):
        return ""
    agent._courage_pending = False
    conclusion = str(getattr(agent, "_courage_last_conclusion", "") or "")
    logger.info("[courage] reminded conclusion=%s", _short(conclusion))
    return (
        f"勇气提醒：你上一轮的结论是「{conclusion}」，主人这轮说“不对 / 就按我说的”，"
        "但没给新证据。有理就坚持并说明理由，有新证据才改。"
    )


__all__ = ["observe_turn", "recall_text"]
