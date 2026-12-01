"""Zero 的双层情绪：短情绪（半衰期 6 小时）+ 14 天心境。纯代码，不调模型。

状态在 ``<home>/memories/mood.json``，每轮结束由代码按对话信号更新；测试模式不写。
情绪只影响语气和主动程度，不影响判断、如实和宪法。
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MOOD_FILE = Path("memories") / "mood.json"
HALF_LIFE_HOURS = 6.0
WINDOW_DAYS = 14

_CORRECTION = ("不对", "错了", "不是这样", "我说过", "重新", "别这样", "又错", "不是这个")
_PRAISE = ("谢谢", "辛苦了", "很好", "不错", "棒", "厉害", "可以了")
_APOLOGY = ("抱歉", "对不起", "我错了", "我重新")


def _home(home: str | Path | None) -> Path:
    if home is not None:
        return Path(home)
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def _path(home: str | Path | None) -> Path:
    return _home(home) / MOOD_FILE


def _load(home: str | Path | None) -> dict[str, Any]:
    try:
        data = json.loads(_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    mood = data.get("mood") if isinstance(data.get("mood"), dict) else {}
    history = data.get("history") if isinstance(data.get("history"), list) else []
    return {"mood": mood, "history": [row for row in history if isinstance(row, dict)]}


def _save(home: str | Path | None, data: dict[str, Any]) -> None:
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _decayed(mood: dict[str, Any], now: float) -> dict[str, Any]:
    """Exponential decay toward calm; arousal relaxes toward its resting level."""
    at = float(mood.get("at") or 0.0)
    if not at:
        return {"label": "平稳", "valence": 0.0, "arousal": 0.3, "cause": "", "at": now}
    hours = max(0.0, (now - at) / 3600.0)
    factor = 0.5 ** (hours / HALF_LIFE_HOURS)
    valence = float(mood.get("valence") or 0.0) * factor
    resting = 0.3
    arousal = resting + (float(mood.get("arousal") or resting) - resting) * factor
    return {
        "label": str(mood.get("label") or ""), "valence": valence, "arousal": arousal,
        "cause": str(mood.get("cause") or ""), "at": now,
    }


def _label(valence: float) -> str:
    if valence <= -0.45:
        return "低落"
    if valence <= -0.15:
        return "有点闷"
    if valence < 0.15:
        return "平稳"
    if valence < 0.45:
        return "不错"
    return "开心"


def _test_turn(user_text: str) -> bool:
    try:
        from agent.review_signals import learning_disabled

        if learning_disabled(user_text or ""):
            return True
    except Exception:
        pass
    return os.environ.get("HERMES_NO_LEARN", "") not in ("", "0", "false", "False")


def record_turn(home: str | Path | None, user_text: str, assistant_text: str = "",
                *, now: float | None = None) -> dict[str, Any] | None:
    """Update the short mood from this turn's signals; returns the new mood (None in test mode)."""
    from agent.internal_prompts import is_internal
    from agent.zero_only import is_zero

    if not is_zero(home) or _test_turn(user_text) or is_internal(user_text):
        return None
    now = time.time() if now is None else now
    data = _load(home)
    mood = _decayed(data.get("mood") or {}, now)
    delta = 0.0
    cause = ""
    text = user_text or ""
    reply = assistant_text or ""
    if any(word in text for word in _CORRECTION):
        delta -= 0.35
        cause = "被纠正"
    if any(word in text for word in _PRAISE):
        delta += 0.30
        cause = cause or "被肯定"
    if any(word in reply for word in _APOLOGY) and delta >= 0:
        delta -= 0.10
        cause = cause or "出了差错"
    valence = max(-1.0, min(1.0, mood["valence"] + delta))
    arousal = max(0.0, min(1.0, mood["arousal"] + (0.15 if delta else -0.05)))
    label = _label(valence)
    new_mood = {"label": label, "valence": valence, "arousal": arousal,
                "cause": cause or mood.get("cause") or "", "at": now}
    history = [row for row in data["history"]
               if isinstance(row.get("at"), (int, float)) and now - float(row["at"]) <= WINDOW_DAYS * 86400]
    history.append({"at": now, "valence": valence})
    _save(home, {"mood": new_mood, "history": history})
    logger.info("[mood] valence=%.2f arousal=%.2f label=%s cause=%s",
                valence, arousal, label, new_mood["cause"] or "-")
    return new_mood


def current(home: str | Path | None = None, *, now: float | None = None) -> dict[str, Any]:
    from agent.zero_only import is_zero

    now = time.time() if now is None else now
    if not is_zero(home):
        return {"label": "平稳", "valence": 0.0, "arousal": 0.3, "cause": "", "at": now, "baseline": 0.0}
    data = _load(home)
    mood = _decayed(data.get("mood") or {}, now)
    if not mood.get("label"):
        mood["label"] = _label(float(mood.get("valence") or 0.0))
    history = [row for row in data["history"]
               if isinstance(row.get("at"), (int, float)) and now - float(row["at"]) <= WINDOW_DAYS * 86400]
    values = [float(row.get("valence") or 0.0) for row in history]
    mood["baseline"] = sum(values) / len(values) if values else 0.0
    return mood


def describe(home: str | Path | None = None, *, now: float | None = None) -> str:
    """One short clause for the recall block's 现在 line (empty off Zero)."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return ""
    mood = current(home, now=now)
    valence = float(mood.get("valence") or 0.0)
    baseline = float(mood.get("baseline") or 0.0)
    if valence <= -0.15:
        label = str(mood.get("label") or "")
        head = f"现在{label}" if label.startswith("有点") else f"现在有点{label}"
    elif valence >= 0.15:
        head = f"现在{mood['label']}"
    else:
        head = "现在平稳"
    if mood.get("cause"):
        head += f"，因为{mood['cause']}"
    if baseline <= -0.15:
        tail = "这几天整体偏低"
    elif baseline >= 0.15:
        tail = "这几天整体不错"
    else:
        tail = "这几天整体平稳"
    return f"{head}；{tail}"


def emo_value(home: str | Path | None = None, *, now: float | None = None) -> float | None:
    """Signed emotion strength written into memory/daily entries as ``emo=`` (None off Zero)."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return None
    return round(float(current(home, now=now).get("valence") or 0.0), 2)


__all__ = ["current", "describe", "emo_value", "record_turn"]
