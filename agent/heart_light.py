"""心光：后台信号按激活值进入当前意识。纯代码，不调模型。

状态在 ``<home>/memories/heart_light.json``：六类信号各自累加、衰减；越过进入阈值
（迟滞到更低的退出阈值）就被"照到"，最多同时照 3 样。被照到的内容进每轮召回块的
"现在"一行，不进 stable 层。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from datetime import date
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HEART_LIGHT_FILE = Path("memories") / "heart_light.json"
HALF_LIFE_HOURS = 2.0
ENTER_THRESHOLD = 0.8
EXIT_THRESHOLD = 0.5
MAX_TOP = 3

_ANOMALY = ("不对", "错了", "奇怪", "为什么", "异常", "失败")
_THREAT = ("密码", "泄露", "失效", "过期", "截止", "删除", "不可逆", "发布失败")
_DATE_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")


def _home(home: str | Path | None) -> Path:
    if home is not None:
        return Path(home)
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def _path(home: str | Path | None) -> Path:
    return _home(home) / HEART_LIGHT_FILE


def _load(home: str | Path | None) -> dict[str, Any]:
    try:
        data = json.loads(_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    signals = data.get("signals") if isinstance(data, dict) else None
    return {"signals": signals if isinstance(signals, dict) else {}}


def _save(home: str | Path | None, data: dict[str, Any]) -> None:
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _decay(value: float, at: float, now: float) -> float:
    hours = max(0.0, (now - at) / 3600.0)
    return max(0.0, value * 0.5 ** (hours / HALF_LIFE_HOURS))


def _disk_pressure(home: Path) -> float:
    try:
        usage = shutil.disk_usage(str(home))
        free = usage.free / usage.total if usage.total else 1.0
    except OSError:
        return 0.0
    if free < 0.10:
        return 0.9
    if free < 0.20:
        return 0.3
    return 0.0


def _nearest_event(home: Path) -> tuple[int, str] | None:
    """Nearest dated ``kind=event`` entry in MEMORY.md, in days."""
    try:
        from agent.memory_index import split_meta

        text = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    best: tuple[int, str] | None = None
    for entry in text.split("\n§\n"):
        body, meta = split_meta(entry)
        if meta.get("kind", "").lower() != "event":
            continue
        match = _DATE_RE.search(body)
        if not match:
            continue
        try:
            when = date.fromisoformat(match.group(0))
        except ValueError:
            continue
        days = (when - date.today()).days
        if days < 0 or days > 7:
            continue
        if best is None or days < best[0]:
            best = (days, body.strip().lstrip("- ").strip()[:40])
    return best


def update(home: str | Path | None = None, *, query: str = "", recall_hits: int = 0,
           tool_errors: int = 0, now: float | None = None) -> list[dict[str, Any]]:
    """Accumulate this turn's signals and return the signals currently in consciousness."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return []
    now = time.time() if now is None else now
    base = _home(home)
    data = _load(home)
    signals = data["signals"]
    deltas: dict[str, tuple[float, str]] = {}

    from agent.internal_prompts import is_internal

    text = "" if is_internal(query) else (query or "")
    if not text:
        recall_hits = 0
    # Ordinary chat is not a stimulus; only something new, odd or long enough adds salience.
    salience = 0.0
    if any(word in text for word in _ANOMALY):
        salience += 0.55
    if len(text) > 200:
        salience += 0.25
    if salience:
        deltas["salience"] = (salience, text.strip()[:30])

    body = min(0.9, 0.4 * max(0, tool_errors)) + _disk_pressure(base)
    if body:
        deltas["body"] = (body, "运行状态" if not tool_errors else f"连续报错 {tool_errors} 次")

    try:
        from agent import mood as mood_mod

        state = mood_mod.current(base, now=now)
        # mood.current() returns {mood, energy, valence, reason, fatigue, baseline}:
        # intensity = how far valence sits from neutral, scaled by remaining energy.
        valence = float(state.get("valence") or 0.0)
        energy = float(state.get("energy") or 0.0)
        emotion = abs(valence - 5.0) * (energy / 10.0) * 1.5
        if emotion:
            deltas["emotion"] = (emotion, f"情绪{state.get('mood') or ''}")
    except Exception:
        pass

    event = _nearest_event(base)
    if event is not None:
        days, note = event
        deltas["goal"] = (1.0 if days <= 2 else 0.5, f"{note}（{days} 天后）")

    if recall_hits:
        deltas["memory"] = (min(3, recall_hits) * 0.25, f"唤起 {recall_hits} 条记忆")

    if any(word in text for word in _THREAT):
        deltas["threat"] = (0.5, "需要留意的风险")

    for name, (delta, note) in deltas.items():
        row = signals.get(name) if isinstance(signals.get(name), dict) else {}
        activation = _decay(float(row.get("activation") or 0.0), float(row.get("at") or now), now)
        signals[name] = {
            "activation": min(2.0, activation + delta),
            "at": now, "note": note, "entered": bool(row.get("entered")),
        }
    for name, row in list(signals.items()):
        if name not in deltas and isinstance(row, dict):
            row["activation"] = _decay(float(row.get("activation") or 0.0), float(row.get("at") or now), now)
            row["at"] = now

    entered: list[dict[str, Any]] = []
    for name, row in signals.items():
        if not isinstance(row, dict):
            continue
        activation = float(row.get("activation") or 0.0)
        was = bool(row.get("entered"))
        if not was and activation >= ENTER_THRESHOLD:
            row["entered"] = True
            logger.info("[heart-light] enter=%s activation=%.2f note=%s", name, activation, row.get("note") or "")
        elif was and activation < EXIT_THRESHOLD:
            row["entered"] = False
        if row.get("entered"):
            entered.append({"name": name, "activation": round(activation, 2), "note": row.get("note") or ""})
    entered.sort(key=lambda item: item["activation"], reverse=True)
    _save(home, {"signals": signals})
    return entered[:MAX_TOP]


def describe(home: str | Path | None = None, *, now: float | None = None) -> str:
    from agent.zero_only import is_zero

    if not is_zero(home):
        return ""
    now = time.time() if now is None else now
    data = _load(home)
    entered: list[dict[str, Any]] = []
    for name, row in (data.get("signals") or {}).items():
        if not isinstance(row, dict) or not row.get("entered"):
            continue
        activation = _decay(float(row.get("activation") or 0.0), float(row.get("at") or now), now)
        if activation < EXIT_THRESHOLD:
            continue
        entered.append({"name": name, "activation": round(activation, 2), "note": row.get("note") or ""})
    entered.sort(key=lambda item: item["activation"], reverse=True)
    if not entered:
        return ""
    parts = [f"{item['note'] or item['name']}（{item['activation']:.1f}）" for item in entered[:MAX_TOP]]
    return "心光照到：" + "、".join(parts)


def probe(home: str | Path | None = None, *, now: float | None = None) -> str:
    """Heartbeat monitor: one line per entered signal, empty when nothing is lit."""
    from agent.zero_only import is_zero

    if not is_zero(home):
        return ""
    now = time.time() if now is None else now
    data = _load(home)
    lines = []
    for name, row in (data.get("signals") or {}).items():
        if not isinstance(row, dict) or not row.get("entered"):
            continue
        activation = _decay(float(row.get("activation") or 0.0), float(row.get("at") or now), now)
        if activation >= EXIT_THRESHOLD:
            lines.append(f"{name}\t{activation:.2f}\t{row.get('note') or ''}")
    return "\n".join(sorted(lines))


__all__ = ["ENTER_THRESHOLD", "EXIT_THRESHOLD", "describe", "probe", "update"]
