r"""Zero 的双层情绪：底色（跨天）+ 当前会话（70% 权重）+ 疲劳。纯代码写状态，
auxiliary 模型写 reason；注入只进「现在」那一行。

搬回旧 Zero（D:\ZeroProjects\data-archived-2026-11-28-151846）与 Alma 的做法：
- emotion.json：{mood, energy 0-10, valence 0-10, reason: 一句自然语言}
- emotions/base.md：底色心情（frontmatter + 散文），6 小时衰减
- emotions/context/<会话>.md：每会话自己的情绪，2 小时衰减
- fatigue.json：疲劳，按消息数和时间算（awake / tired / sleepy）
- 混合 = 底色 30% + 当前会话 70%；衰减回归的是默认性格（好奇、带点刺、热），不是中性
- reason 由模型自己写；关键词规则只在 auxiliary 不可用时兜底

情绪只影响语气和长短，不影响判断、如实和宪法。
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
BASE_HALF_LIFE_HOURS = 6.0
CONTEXT_HALF_LIFE_HOURS = 2.0
FATIGUE_FILE = Path("memories") / "fatigue.json"
FATIGUE_AWAKE = 3.0
FATIGUE_TIRED = 6.0
FATIGUE_SLEEPY = 8.0
# Messages since the last long rest before fatigue starts climbing.
FATIGUE_MSG_THRESHOLD = 40

# The default temperament Zero regresses to (not neutral): curious, a bit prickly, warm.
_BASE_MOOD = "curious"
_BASE_ENERGY = 7.0
_BASE_VALENCE = 5.0

_CORRECTION = ("不对", "错了", "不是这样", "我说过", "重新", "别这样", "又错", "不是这个")
_PRAISE = ("谢谢", "辛苦了", "很好", "不错", "棒", "厉害", "可以了")
_APOLOGY = ("抱歉", "对不起", "我错了", "我重新")

# Where per-session context lives (keyed by a session slug).
_CONTEXT_DIR = Path("memories") / "mood-context"


def _home(home: str | Path | None) -> Path:
    if home is not None:
        return Path(home)
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _decayed_toward_base(value: float, at: float, base: float, half_life: float, *, now: float) -> float:
    """Exponential decay toward the default temperament, not toward neutral."""
    if not at:
        return value
    hours = max(0.0, (now - at) / 3600.0)
    factor = 0.5 ** (hours / half_life)
    return value * factor + base * (1.0 - factor)


def _slug(home: str | Path | None, session_key: str | None) -> str:
    raw = (session_key or "").strip() or "default"
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in raw)[:80] or "default"


def _load_layer(home: str | Path | None, name: str, session_key: str | None) -> dict[str, Any]:
    """Read one layer. Context prefers the single mood.json (canonical store);
    the per-session mirror under mood-context/ is the Alma-layout copy."""
    if name == "base":
        data = _load_json(_home(home) / MOOD_FILE)
        return data.get("base") if isinstance(data.get("base"), dict) else {}
    data = _load_json(_home(home) / MOOD_FILE)
    layer = data.get("context", {}).get(_slug(home, session_key))
    if isinstance(layer, dict) and layer:
        return layer
    # Fall back to the pre-migration single-layer file.
    legacy = _load_json(_home(home) / MOOD_FILE)
    return legacy.get("mood") if isinstance(legacy.get("mood"), dict) else {}


def _record_context_dir(home: str | Path | None, session_key: str | None, layer: dict[str, Any]) -> None:
    """Mirror the context layer into memories/mood-context/<slug>.json (Alma layout)."""
    path = _home(home) / _CONTEXT_DIR / f"{_slug(home, session_key)}.json"
    data = _load_json(path)
    merged = dict(data)
    merged.update(layer)
    _save_json(path, merged)


def _record_layer(home: str | Path | None, name: str, session_key: str | None, layer: dict[str, Any]) -> None:
    if name == "base":
        data = _load_json(_home(home) / MOOD_FILE)
        data["base"] = layer
        _save_json(_home(home) / MOOD_FILE, data)
    else:
        data = _load_json(_home(home) / MOOD_FILE)
        data.setdefault("context", {})
        data["context"][_slug(home, session_key)] = layer
        _record_context_dir(home, session_key, layer)
        _save_json(_home(home) / MOOD_FILE, data)


def _fatigue_read(home: str | Path | None, *, now: float | None = None) -> dict[str, Any]:
    """Read-only fatigue level (never mutates fatigue.json or messageCount)."""
    now = time.time() if now is None else now
    data = _load_json(_home(home) / FATIGUE_FILE)
    count = float(data.get("messageCount") or 0.0)
    last = float(data.get("lastMessageTime") or 0.0)
    rest = float(data.get("lastRestTime") or 0.0)
    hours_since_rest = max(0.0, (now - rest) / 3600.0) if rest else 0.0
    hours_since_message = max(0.0, (now - last) / 3600.0) if last else 0.0
    effective = count if hours_since_message < 1.0 else 0.0
    score = min(10.0, effective * 0.15 + hours_since_rest * 0.4)
    level = "awake" if score < FATIGUE_TIRED else ("tired" if score < FATIGUE_SLEEPY else "sleepy")
    return {"level": level, "score": round(score, 2)}


def _fatigue(home: str | Path | None, *, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    data = _load_json(_home(home) / FATIGUE_FILE)
    count = float(data.get("messageCount") or 0.0)
    last = float(data.get("lastMessageTime") or 0.0)
    rest = float(data.get("lastRestTime") or 0.0)
    hours_since_rest = max(0.0, (now - rest) / 3600.0) if rest else 0.0
    hours_since_message = max(0.0, (now - last) / 3600.0) if last else 0.0
    # A message older than an hour stops accumulating: idle time is rest.
    effective = count if hours_since_message < 1.0 else 0.0
    score = min(10.0, effective * 0.15 + hours_since_rest * 0.4)
    level = "awake" if score < FATIGUE_TIRED else ("tired" if score < FATIGUE_SLEEPY else "sleepy")
    data["fatigue"] = round(score, 2)
    if hours_since_message < 1.0:
        data["messageCount"] = int(count) + 1
    else:
        data["messageCount"] = 1
    data["lastMessageTime"] = now
    data["lastRestTime"] = rest or now
    _save_json(_home(home) / FATIGUE_FILE, data)
    return {"level": level, "score": round(score, 2)}


def _test_mode(home: str | Path | None, user_text: str) -> bool:
    try:
        from agent.review_signals import learning_disabled

        if learning_disabled(user_text or ""):
            return True
    except Exception:
        pass
    return os.environ.get("HERMES_NO_LEARN", "") not in ("", "0", "false", "False")


def record_turn(
    home: str | Path | None,
    user_text: str,
    assistant_text: str = "",
    *,
    session_key: str | None = None,
    now: float | None = None,
    reason: str | None = None,
) -> dict[str, Any] | None:
    """Update the current session's mood layer from this turn; returns the layer (None off Zero / test mode).

    ``reason`` is supplied by the auxiliary model (see ``write_reason``); the keyword
    rules are the fallback only when no model is available.
    """
    from agent.internal_prompts import is_internal
    from agent.zero_only import is_zero

    if not is_zero(home) or _test_mode(home, user_text) or is_internal(user_text):
        return None
    now = time.time() if now is None else now
    layer = dict(_load_layer(home, "context", session_key))
    at = float(layer.get("updated") or 0.0)
    hours = max(0.0, (now - at) / 3600.0) if at else 0.0
    factor = 0.5 ** (hours / CONTEXT_HALF_LIFE_HOURS) if at else 0.0
    energy = float(layer.get("energy") or _BASE_ENERGY)
    valence = float(layer.get("valence") or _BASE_VALENCE)
    mood = str(layer.get("mood") or _BASE_MOOD)
    if factor:
        energy = _decayed_toward_base(energy, at, _BASE_ENERGY, CONTEXT_HALF_LIFE_HOURS, now=now)
        valence = _decayed_toward_base(valence, at, _BASE_VALENCE, CONTEXT_HALF_LIFE_HOURS, now=now)
        mood = mood if factor > 0.5 else _BASE_MOOD
    text = user_text or ""
    reply = assistant_text or ""
    delta = 0.0
    if any(word in text for word in _CORRECTION):
        delta -= 1.5
    if any(word in text for word in _PRAISE):
        delta += 1.5
    if any(word in reply for word in _APOLOGY) and delta >= 0:
        delta -= 0.8
    valence = max(0.0, min(10.0, valence + delta))
    energy = max(1.0, min(10.0, energy - 0.15))
    new_layer = {
        "mood": mood,
        "energy": round(energy, 1),
        "valence": round(valence, 1),
        "delta": round(delta, 2),
        "reason": (reason or "").strip() or layer.get("reason") or "",
        "reason_updated": float(layer.get("reason_updated") or 0.0),
        "updated": now,
    }
    _record_layer(home, "context", session_key, new_layer)
    fatigue = _fatigue(home, now=now)
    logger.info(
        "[mood] session=%s mood=%s valence=%.1f energy=%.1f fatigue=%s reason=%s",
        _slug(home, session_key), new_layer["mood"], valence, energy, fatigue["level"],
        new_layer["reason"] or "-",
    )
    return new_layer


def write_reason(
    home: str | Path | None,
    user_text: str,
    assistant_text: str,
    *,
    session_key: str | None = None,
    min_interval_seconds: float = 0.0,
) -> None:
    """Ask the auxiliary (cheap) model for a one-line natural-language reason for the current mood.

    Alma's Telegram channel does the same: after each turn the cheap model reads the
    recent messages and writes the emotion. Best-effort — a failure keeps the keyword
    fallback reason in place. ``min_interval_seconds`` throttles back-to-back calls
    when valence did not shift.
    """
    from agent.auxiliary_client import call_llm, extract_content_or_reasoning
    from agent.zero_only import is_zero

    if not is_zero(home) or _test_mode(home, user_text):
        return
    if min_interval_seconds > 0:
        existing = _load_layer(home, "context", session_key)
        last_at = float(existing.get("reason_updated") or 0.0)
        if existing.get("reason") and last_at and (time.time() - last_at) < min_interval_seconds:
            logger.debug("[mood] reason throttled session=%s", _slug(home, session_key))
            return
    transcript = "\n".join(
        f"{'你' if role == 'user' else '我'}：{content[:300]}"
        for role, content in _recent_messages(home, 10)
    )
    if not transcript.strip():
        # The session store is empty (fresh home, or a session that has not
        # flushed yet): the turn itself is the transcript — the auxiliary model
        # still gets a chance to write the reason.
        transcript = f"你：{user_text[:300]}\n我：{assistant_text[:300]}"
    try:
        response = call_llm(
            task="zero_mood",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "你是 Zero 的情绪记录员。只输出一行中文，第一句写此刻的心情（一个词），"
                        "后面写原因——一句自然的话，不超过 40 字，不写规则、不写判断。"
                        "格式：心情|原因"
                    ),
                },
                {"role": "user", "content": f"最近的对话：\n{transcript}\n\n一句话写下 Zero 此刻为什么是这个心情。"},
            ],
            temperature=0.3,
            max_tokens=80,
        )
        raw = (extract_content_or_reasoning(response) or "").strip()
        if "|" not in raw:
            return
        mood, _, reason = raw.partition("|")
        layer = _load_layer(home, "context", session_key)
        if not layer:
            # No record_turn ran for this session yet (fresh session): seed the
            # layer from this turn so the reason is not lost.
            layer = {
                "mood": _BASE_MOOD,
                "energy": _BASE_ENERGY,
                "valence": _BASE_VALENCE,
                "reason": "",
                "updated": time.time(),
            }
        layer["mood"] = mood.strip()[:20] or layer.get("mood") or _BASE_MOOD
        layer["reason"] = reason.strip()[:120]
        now_ts = time.time()
        layer["reason_updated"] = now_ts
        layer["updated"] = now_ts
        _record_layer(home, "context", session_key, layer)
        logger.info("[mood] reason updated session=%s mood=%s reason=%s",
                    _slug(home, session_key), layer["mood"], layer["reason"])
    except Exception as exc:  # auxiliary unavailable: keep the keyword fallback
        logger.debug("[mood] auxiliary reason skipped: %s", exc)


def _recent_messages(home: str | Path | None, limit: int) -> list[tuple[str, str]]:
    """The last ``limit`` human/assistant turns from the session store (best effort)."""
    try:
        from hermes_constants import get_hermes_home

        sessions_dir = Path(home or get_hermes_home()) / "sessions"
        rows = []
        for path in sorted(sessions_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:1]:
            data = _load_json(path)
            history = data.get("messages") if isinstance(data.get("messages"), list) else []
            for item in history[-limit * 2:]:
                if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
                    content = str(item.get("content") or "")
                    if content.strip():
                        rows.append((str(item["role"]), content))
        return rows[-limit:]
    except Exception:
        return []


def set_base(home: str | Path | None, reason: str, *, now: float | None = None) -> None:
    """Set tomorrow's base mood from today's conversation (daily job, after 23:00)."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return
    now = time.time() if now is None else now
    data = _load_json(_home(home) / MOOD_FILE)
    base = data.get("base") if isinstance(data.get("base"), dict) else {}
    energy = float(base.get("energy") if base.get("energy") is not None else _BASE_ENERGY)
    valence = float(base.get("valence") if base.get("valence") is not None else _BASE_VALENCE)
    context = data.get("context") if isinstance(data.get("context"), dict) else {}
    values = [
        float(layer.get("valence") or 0.0)
        for layer in context.values()
        if isinstance(layer, dict)
    ]
    if values:
        valence = valence * 0.4 + (sum(values) / len(values)) * 0.6
    energy = max(1.0, min(10.0, energy - 0.5))
    data["base"] = {
        "mood": str(base.get("mood") or _BASE_MOOD),
        "energy": round(energy, 1),
        "valence": round(valence, 1),
        "reason": (reason or "").strip()[:120],
        "updated": now,
    }
    _save_json(_home(home) / MOOD_FILE, data)
    logger.info("[mood] base set: valence=%.1f energy=%.1f reason=%s",
                data["base"]["valence"], data["base"]["energy"], data["base"]["reason"] or "-")


def current(
    home: str | Path | None = None, *, session_key: str | None = None, now: float | None = None,
) -> dict[str, Any]:
    """The mixed mood: base 30% + current session 70%, plus fatigue."""
    from agent.zero_only import is_zero

    now = time.time() if now is None else now
    if not is_zero(home):
        return {"mood": _BASE_MOOD, "energy": _BASE_ENERGY, "valence": _BASE_VALENCE,
                "reason": "", "fatigue": "awake", "baseline": 0.0}
    data = _load_json(_home(home) / MOOD_FILE)
    base = data.get("base") if isinstance(data.get("base"), dict) else {}
    context = _load_layer(home, "context", session_key)
    b_at = float(base.get("updated") or 0.0)
    c_at = float(context.get("updated") or 0.0)
    b_factor = 0.5 ** (max(0.0, (now - b_at) / 3600.0) / BASE_HALF_LIFE_HOURS) if b_at else 0.0
    c_factor = 0.5 ** (max(0.0, (now - c_at) / 3600.0) / CONTEXT_HALF_LIFE_HOURS) if c_at else 0.0
    b_energy = float(base.get("energy") or _BASE_ENERGY)
    b_valence = float(base.get("valence") or _BASE_VALENCE)
    c_energy = float(context.get("energy") or _BASE_ENERGY)
    c_valence = float(context.get("valence") or _BASE_VALENCE)
    if b_at:
        b_energy = _decayed_toward_base(b_energy, b_at, _BASE_ENERGY, BASE_HALF_LIFE_HOURS, now=now)
        b_valence = _decayed_toward_base(b_valence, b_at, _BASE_VALENCE, BASE_HALF_LIFE_HOURS, now=now)
    if c_at:
        c_energy = _decayed_toward_base(c_energy, c_at, _BASE_ENERGY, CONTEXT_HALF_LIFE_HOURS, now=now)
        c_valence = _decayed_toward_base(c_valence, c_at, _BASE_VALENCE, CONTEXT_HALF_LIFE_HOURS, now=now)
    energy = b_energy * 0.3 + c_energy * 0.7
    valence = b_valence * 0.3 + c_valence * 0.7
    fatigue = _fatigue_read(home, now=now)["level"]
    return {
        "mood": str(context.get("mood") or base.get("mood") or _BASE_MOOD),
        "energy": round(max(1.0, min(10.0, energy)), 1),
        "valence": round(max(0.0, min(10.0, valence)), 1),
        "reason": str(context.get("reason") or base.get("reason") or ""),
        "fatigue": fatigue,
        "baseline": round(b_valence, 1),
    }


def describe(home: str | Path | None = None, *, session_key: str | None = None, now: float | None = None) -> str:
    """One clause for the recall block's 现在 line (empty off Zero)."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return ""
    mood = current(home, session_key=session_key, now=now)
    valence = float(mood.get("valence") or 0.0)
    baseline = float(mood.get("baseline") or 0.0)
    label = _valence_label(valence)
    head = f"现在{label}"
    if mood.get("reason"):
        head += f"，{mood['reason']}"
    if baseline <= 3.0:
        tail = "底色这几天偏低"
    elif baseline >= 7.0:
        tail = "底色这几天不错"
    else:
        tail = "底色这几天平常"
    fatigue = mood.get("fatigue") or "awake"
    if fatigue != "awake":
        head += f"，累了（{fatigue}）"
    return f"{head}；{tail}"


def _valence_label(valence: float) -> str:
    if valence <= 2.5:
        return "低落"
    if valence <= 4.0:
        return "有点闷"
    if valence < 6.0:
        return "平稳"
    if valence < 8.0:
        return "不错"
    return "开心"


def emo_value(home: str | Path | None = None, *, session_key: str | None = None, now: float | None = None) -> float | None:
    """Signed emotion strength written into memory/daily entries as ``emo=`` (None off Zero)."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return None
    return round(float(current(home, session_key=session_key, now=now).get("valence") or 0.0) - 5.0, 1)


__all__ = ["current", "describe", "emo_value", "record_turn", "set_base", "write_reason"]
