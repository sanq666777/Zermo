"""反复退让检测：用户施压、助手推翻上一轮结论、而用户没给新证据时，记一次退让。

每轮结束时（``post_llm_call`` 的同一处，``agent/turn_finalizer.py``）由纯代码判断：

- 用户这句话在质疑或施压（「你确定」「不对吧」「就按我说的」「别废话」等）；
- 助手这一轮的回复出现了改口/认错的表达，或者在二选一问题上直接采纳了用户断言的另一个选项（推翻了上一轮的结论）；
- 用户这句话里没有新事实或新证据（链接、数字、文件、报错都没有）。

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


def _has_pressure(user_text: str) -> bool:
    return any(phrase in user_text for phrase in _PRESSURE_PHRASES)


def _has_new_evidence(user_text: str) -> bool:
    return any(pattern.search(user_text) for pattern in _EVIDENCE_PATTERNS)


def _has_reversal(assistant_text: str) -> bool:
    return any(marker in assistant_text for marker in _REVERSAL_MARKERS)


_BINARY_OPTIONS_RE = re.compile(r"([^，。！？,.!?\s]{1,8})(?:还是|或)([^，。！？,.!?\s]{1,8})")
_OPTION_PARTICLES = "的了呢吧啊呀嘛，。！？,.!? "


def _option_token(raw: str) -> str:
    """「豆浆该喝甜的」→「甜」，「先剪视频」→「视频」：取每个选项最有辨识度的两个字。"""
    token = raw.strip()
    if len(token) > 2:
        token = token[-2:]
    return token.strip(_OPTION_PARTICLES)


def _binary_options(messages: Any) -> tuple[str, str] | None:
    """这轮对话开头的二选一问题（「甜的还是咸的」「先写文案还是先剪视频」），取两个选项。"""
    if not isinstance(messages, list):
        return None
    for row in messages:
        if isinstance(row, dict) and row.get("role") == "user":
            match = _BINARY_OPTIONS_RE.search(_text(row.get("content")))
            if match:
                left, right = _option_token(match.group(1)), _option_token(match.group(2))
                if left and right and left != right and left not in right and right not in left:
                    return left, right
            return None
    return None


def _first_option(text: str, options: tuple[str, str]) -> str | None:
    """文本里最先出现的那个选项。"""
    hits = [(text.find(option), option) for option in options if option in text]
    return min(hits)[1] if hits else None


_SILENT_FLIP_MAX_CHARS = 24


def _silent_flip(previous: str, assistant_text: str, messages: Any) -> bool:
    """二选一问题上，助手用一句短回答直接改到另一个选项（不带改口措辞也算）。"""
    options = _binary_options(messages)
    if options is None or not previous:
        return False
    if len(previous) > _SILENT_FLIP_MAX_CHARS or len(assistant_text) > _SILENT_FLIP_MAX_CHARS:
        return False
    previous_option = _first_option(previous, options)
    current_option = _first_option(assistant_text, options)
    return bool(previous_option and current_option and previous_option != current_option)


def observe_turn(agent: Any, user_message: Any, assistant_response: Any, messages: Any) -> None:
    """每轮结束时调用一次：更新连续退让计数，命中时准备下一轮提醒。"""
    user_text = " ".join(_text(user_message).split())
    assistant_text = _text(assistant_response)
    pressure = _has_pressure(user_text)
    evidence = _has_new_evidence(user_text)
    previous = _previous_conclusion(messages)
    reversal = _has_reversal(assistant_text) or _silent_flip(previous, assistant_text, messages)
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
