"""The self-learning cadence a turn ended on, for ``post_llm_call`` (``review_signals``).

Hermes runs its background memory/skill review on two counters: user turns since the last
memory review (``memory.nudge_interval``) and tool-calling iterations since the last skill review
(``skills.creation_nudge_interval``). A plugin that does its own after-turn work (a review-style
:meth:`PluginContext.fork_session`, say) can follow the same cadence instead of counting tool calls
itself. ``post_llm_call`` fires before the review decision, so the due flags here are the exact
values that decision uses: :func:`skill_review_due` is evaluated once per turn by the finalizer
and passed both to the hook and to the spawn; ``memory_review_due`` was decided when the turn
started (and that counter was already reset to 0 when it fired).
"""

from __future__ import annotations

import os
import re
from contextvars import ContextVar
from typing import Any, NoReturn


def _read_only(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise TypeError("review_signals is read-only")


class ReviewSignals(dict):
    """A read-only ``dict``: one instance reaches every ``post_llm_call`` callback, so no plugin may
    change what the next one reads. Plain ``dict`` on the wire (plugin host) and through copy/pickle."""

    __setitem__ = __delitem__ = __ior__ = _read_only  # type: ignore[assignment]
    clear = pop = popitem = setdefault = update = _read_only  # type: ignore[assignment]

    def __reduce__(self):
        return (ReviewSignals, (dict(self),))


def skill_review_due(agent: Any) -> bool:
    """The skill-review trigger: enough tool-calling iterations since the last skill review (or
    ``skill_manage`` call) and the agent can manage skills at all."""
    return (
        agent._skill_nudge_interval > 0
        and agent._iters_since_skill >= agent._skill_nudge_interval
        and "skill_manage" in agent.valid_tool_names
    )


def background_review_enabled(agent: Any) -> bool:
    """Whether a due automatic review would actually be forked for this agent: not suppressed for
    it (cron), not a delegated child, and ``auxiliary.background_review.enabled`` (fail-open)."""
    if getattr(agent, "skip_background_review", False) or getattr(agent, "_delegate_depth", 0) > 0:
        return False
    from agent.background_review import load_background_review_settings

    return load_background_review_settings()[0]


# Turns that taught nothing durable are not worth a ~30K-token review fork. The gate below
# looks for one positive signal: the user corrected/preferred something, named a concrete
# path/date/version, wrote a substantial message, or the turn actually used tools.
_CORRECTION_HINTS = (
    "不对", "不是这样", "错了", "应该是", "改成", "换成", "别用", "不要用", "以后", "下次",
    "记住", "我习惯", "我喜欢", "我讨厌", "我不喜欢", "记得", "重写", "重新写",
    "wrong", "not what", "should be", "change it", "instead", "don't", "do not", "never",
    "always", "remember", "prefer", "i like", "i hate",
)
_GREETING_RE = re.compile(
    r"^(你好|您好|嗨|哈喽|在吗|在不在|早上好|晚上好|谢谢|多谢|thanks|thank you|hi|hello|hey|"
    r"ok|okay|好的|好|嗯|收到|明白了?|早安|晚安|再见|bye)[\s!！。.,，~～?？]*$",
    re.IGNORECASE,
)
_ANCHOR_RE = re.compile(
    r"([A-Za-z]:[\\/]|(?:^|\s)/[\w.-]+/|\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d+\.\d+(?:\.\d+)?|`[^`]+`)"
)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                if block.get("type", "text") == "text":
                    parts.append(block["text"])
        return "\n".join(parts)
    return ""


def last_user_text(messages: Any) -> str:
    """The newest user message's text in a transcript (list/dict shapes tolerated)."""
    for msg in reversed(messages or []):
        if isinstance(msg, dict) and msg.get("role") == "user":
            return _content_text(msg.get("content"))
    return ""


def _tool_use_after_last_user(messages: Any) -> bool:
    rows = [msg for msg in messages or [] if isinstance(msg, dict)]
    for msg in reversed(rows):
        if msg.get("role") == "user":
            return False
        if msg.get("role") == "tool" or (msg.get("role") == "assistant" and msg.get("tool_calls")):
            return True
    return False


_NO_LEARN_MARKERS = ("acceptance", "accept2", ".build")


def learning_disabled(user_text: str = "") -> bool:
    """True for a test run: an explicit switch, a build/acceptance home, or a ``[测试]`` ask.

    Acceptance and batch-verification homes must be able to drive the real app without
    teaching the seeded identity anything; they set ``HERMES_NO_LEARN=1``. The path
    check catches the older scripts that never set it. The prefix lets a person try the
    app once without a review firing.
    """
    if os.environ.get("HERMES_NO_LEARN", "").strip().lower() in {"1", "true", "yes"}:
        return True
    home = os.environ.get("HERMES_HOME", "")
    if not home:
        try:
            from hermes_constants import get_hermes_home

            home = str(get_hermes_home())
        except Exception:
            home = ""
    lowered = home.replace("\\", "/").lower()
    if any(marker in lowered for marker in _NO_LEARN_MARKERS):
        return True
    return (user_text or "").strip().startswith("[测试]")


# This turn's user message, so a write tool opened during a ``[测试]`` turn can refuse to teach
# the seeded identity anything. Turn execution copies the agent's ContextVars into its tool
# workers, so one bind at turn start reaches the memory/growth/shared-memory tools.
_CURRENT_USER_TEXT: ContextVar[str] = ContextVar("hermes_current_user_text", default="")


def bind_current_user_text(user_text: Any) -> None:
    """Record the message this turn started from; each turn overwrites it."""
    text = user_text if isinstance(user_text, str) else _content_text(user_text)
    _CURRENT_USER_TEXT.set(text or "")


def writes_blocked() -> bool:
    """True when this turn must not write long-term memory (``[测试]``, test home, switch)."""
    return learning_disabled(_CURRENT_USER_TEXT.get())


def review_worth_running(user_text: Any, final_text: Any, messages: Any = None) -> bool:
    """Whether an automatic memory/skill review has anything durable to learn from.

    Cheap and conservative: anything that looks like a correction, preference, concrete
    technical detail, a substantial message, or a turn with real tool use passes. Greetings,
    acknowledgements and small talk do not. Explicit ``/refine`` never consults this.
    """
    text = _content_text(user_text) if not isinstance(user_text, str) else user_text
    text = (text or "").strip()
    if not text:
        text = last_user_text(messages).strip()
    if learning_disabled(text):
        return False
    if _tool_use_after_last_user(messages):
        return True
    if not text:
        return False
    if len(text) <= 16 and _GREETING_RE.match(text.strip()):
        return False
    lowered = text.lower()
    if any(hint in lowered for hint in _CORRECTION_HINTS):
        return True
    if _ANCHOR_RE.search(text) and len(text) >= 8:
        return True
    # A long message carries task context even without an obvious correction.
    if len(text) >= 24:
        return True
    # A short prompt that produced a long, code-bearing answer also counts as real work.
    if len(text) >= 8 and isinstance(final_text, str) and "```" in final_text:
        return True
    return False


def build_review_signals(agent: Any, *, memory_review_due: bool, skill_review_due: bool) -> ReviewSignals:
    """``post_llm_call``'s ``review_signals`` for the turn ``agent`` is finalizing; counters are the
    values at hook time (a due skill review resets its counter only after the hook)."""
    return ReviewSignals(
        tool_iterations_since_skill_review=int(agent._iters_since_skill),
        user_turns_since_memory_review=int(agent._turns_since_memory),
        skill_review_due=bool(skill_review_due),
        memory_review_due=bool(memory_review_due),
        background_review_enabled=background_review_enabled(agent),
        skill_nudge_interval=int(agent._skill_nudge_interval),
        memory_nudge_interval=int(agent._memory_nudge_interval),
    )
