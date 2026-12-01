"""准点提醒：MEMORY 里 ``kind=event`` 且带明确时间的条目 → 官方 cron 一次性任务。

回顾写入事件后调用 :func:`sync`：能解析出准确时间的，建一个 ``zero-remind-<id>``
一次性任务（``repeat=1``，到点即完成、不再排程）；时间含糊的不建，交回回顾回复里问。
任务脚本到点把事件标成 ``done=1``，写一行 ``[remind] fired``，再把提醒原话交付出去。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

REMIND_PREFIX = "zero-remind-"
LOG_FILE = Path("logs") / "remind.log"

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_REMINDER_WORDS = ("提醒", "叫我", "喊我", "记得", "别忘了", "到点", "闹钟", "待办")
_REL_MINUTES = re.compile(r"(半|\d+|[零一二两三四五六七八九十]+)\s*个?\s*分钟\s*(?:后|之后|以后|内)")
_REL_HOURS = re.compile(r"(半|\d+|[零一二两三四五六七八九十]+)\s*个?\s*小时\s*(?:后|之后|以后)")
_ISO_TIME = re.compile(
    r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})日?(?:[ T]+(\d{1,2})[:：点时](\d{1,2})?分?)?")
_DAY_TIME = re.compile(
    r"(今天|明天|后天|今晚|明早|今早|明晚)\s*(上午|下午|晚上|中午|早上)?\s*"
    r"(\d{1,2})\s*[:：点]\s*(\d{1,2})?")
_DAY_WORD = {"今天": 0, "今晚": 0, "今早": 0, "明天": 1, "明早": 1, "明晚": 1, "后天": 2}


def _num(token: str) -> float | None:
    if token == "半":
        return 0.5
    if token.isdigit():
        return float(token)
    if token and all(ch in _CN_DIGITS for ch in token):
        if token == "十":
            return 10.0
        if token.startswith("十"):
            return 10.0 + _CN_DIGITS.get(token[1:], 0)
        if token.endswith("十"):
            return _CN_DIGITS.get(token[0], 0) * 10.0
        value = 0
        for ch in token:
            value = value * 10 + _CN_DIGITS[ch]
        return float(value)
    return None


def _clock(hour: int, minute: int, period: str | None) -> tuple[int, int] | None:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    if period in ("下午", "晚上") and hour < 12:
        hour += 12
    if period == "中午" and hour < 11:
        hour += 12
    return hour, minute


def parse_when(body: str, meta: dict[str, str] | None, now: datetime) -> datetime | None:
    """The exact local time an event asks for, or None when it is not precise enough."""
    meta = meta or {}
    for key in ("remind", "remind_at", "when"):
        raw = (meta.get(key) or "").strip()
        if not raw:
            continue
        with_time = raw.replace("/", "-").replace(" ", "T")
        for candidate in (with_time, raw):
            try:
                parsed = datetime.fromisoformat(candidate)
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=now.tzinfo)
            return parsed

    text = body or ""
    match = _REL_MINUTES.search(text)
    if match:
        amount = _num(match.group(1))
        if amount:
            return now + timedelta(minutes=amount)
    match = _REL_HOURS.search(text)
    if match:
        amount = _num(match.group(1))
        if amount:
            return now + timedelta(hours=amount)

    match = _ISO_TIME.search(text)
    if match:
        year, month, day, hour, minute = match.groups()
        if hour is None:
            return None
        clock = _clock(int(hour), int(minute or 0), None)
        if clock is None:
            return None
        try:
            return now.replace(year=int(year), month=int(month), day=int(day),
                               hour=clock[0], minute=clock[1], second=0, microsecond=0)
        except ValueError:
            return None

    match = _DAY_TIME.search(text)
    if match:
        day_word, period, hour, minute = match.groups()
        clock = _clock(int(hour), int(minute or 0), period)
        if clock is None:
            return None
        target = now + timedelta(days=_DAY_WORD[day_word])
        return target.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    return None


def event_id(body: str) -> str:
    return hashlib.sha1((body or "").strip().encode("utf-8")).hexdigest()[:10]


def _say(body: str) -> str:
    """The reminder itself: the action, without the scheduling clause."""
    text = body.strip().lstrip("- ").strip()
    for pattern in (_REL_MINUTES, _REL_HOURS):
        text = pattern.sub("", text)
    text = re.sub(r"^(?:请|到时候|到点|时间到了?|记得)?\s*(?:提醒我|叫我|喊我|提醒主人)\s*", "", text)
    text = text.strip(" ，,。.！!；;：:")
    return text or body.strip()


def _events(home: Path) -> list[tuple[str, dict[str, str]]]:
    from agent.memory_index import split_meta

    try:
        text = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    found = []
    for entry in text.split("\n§\n"):
        body, meta = split_meta(entry)
        body = body.strip()
        if not body or meta.get("kind", "").lower() != "event":
            continue
        if meta.get("done", "").lower() in {"1", "true", "yes"}:
            continue
        found.append((body.lstrip("- ").strip(), meta))
    return found


def _job_names(home: Path) -> set[str]:
    try:
        data = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    return {str(job.get("name") or "") for job in data.get("jobs") or [] if isinstance(job, dict)}


_SCRIPT_TEMPLATE = '''"""One-shot reminder written by agent.reminders (event __EVENT_ID__)."""
import os
import re
import sys
from datetime import datetime
from pathlib import Path

# The runner decodes cron-script stdout as UTF-8 on Windows; keep the script's
# output on the same encoding so Chinese reminders don't come back as GBK bytes.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

EVENT_ID = __EVENT_ID__
BODY = __BODY__
SAY = __SAY__

home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
memory = home / "memories" / "MEMORY.md"


def _plain(entry):
    return entry.strip().lstrip("- ").strip()


def _mark_done():
    try:
        text = memory.read_text(encoding="utf-8-sig")
    except OSError:
        return
    entries = text.split("\\n§\\n")
    changed = False
    for index, entry in enumerate(entries):
        match = re.search(r"<!--\\s*mem\\s+(.*?)-->", entry, re.S)
        body = entry[:match.start()] if match else entry
        if _plain(body) != BODY:
            continue
        meta = match.group(1) if match else ""
        if re.search(r"(?:^|\\s)done=(?:1|true|yes)(?:\\s|$)", meta):
            return
        if match:
            entries[index] = (entry[:match.start()] + "<!-- mem " + meta.rstrip()
                              + " done=1 -->" + entry[match.end():])
        else:
            entries[index] = entry.rstrip() + " <!-- mem kind=event done=1 -->"
        changed = True
        break
    if changed:
        tmp = memory.with_suffix(".tmp")
        tmp.write_text("\\n§\\n".join(entries), encoding="utf-8")
        tmp.replace(memory)


def _log():
    try:
        path = home / "logs" / "remind.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("[remind] fired id=%s at=%s\\n"
                         % (EVENT_ID, datetime.now().isoformat(timespec="minutes")))
    except OSError:
        pass


_mark_done()
_log()
print(SAY)
'''


def _write_script(home: Path, eid: str, body: str, say: str) -> str:
    name = f"zero_remind_{eid}.py"
    script = (_SCRIPT_TEMPLATE
              .replace("__EVENT_ID__", repr(eid))
              .replace("__BODY__", repr(body))
              .replace("__SAY__", repr(say)))
    folder = home / "scripts"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(script, encoding="utf-8")
    return name


def _log_line(home: Path, line: str) -> None:
    logger.info(line)
    try:
        path = home / LOG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def sync(home: str | Path | None = None, *, now: datetime | None = None,
         origin: dict[str, str] | None = None) -> dict[str, Any]:
    """Schedule one-shot reminders for new events; return what was scheduled or left unclear."""
    from agent.zero_only import is_zero
    from hermes_constants import get_hermes_home

    if not is_zero(home):
        return {"scheduled": [], "ambiguous": [], "skipped": []}
    base = Path(home) if home is not None else Path(get_hermes_home())
    if now is None:
        import hermes_time

        now = hermes_time.now()

    scheduled: list[dict[str, str]] = []
    ambiguous: list[str] = []
    skipped: list[str] = []
    names = _job_names(base)

    for body, meta in _events(base):
        when = parse_when(body, meta, now)
        if when is None:
            if any(word in body for word in _REMINDER_WORDS):
                ambiguous.append(body)
            continue
        eid = event_id(body)
        name = REMIND_PREFIX + eid
        if name in names:
            continue
        if when <= now:
            skipped.append(body)
            continue
        say = _say(body)
        script = _write_script(base, eid, body, say)
        try:
            from cron.jobs import create_job

            job = create_job(
                prompt=f"到点了：{say}",
                schedule=when.isoformat(),
                name=name,
                repeat=1,
                deliver="origin" if origin else "local",
                origin=origin,
                script=script,
                no_agent=True,
            )
        except Exception as exc:
            logger.warning("[remind] failed to schedule %s: %s", name, exc)
            continue
        names.add(name)
        _log_line(base, f"[remind] scheduled id={eid} run_at={when.isoformat(timespec='minutes')} job={job.get('id')}")
        scheduled.append({"id": eid, "run_at": when.isoformat(timespec="minutes"),
                          "say": say, "job": str(job.get("id") or "")})
    return {"scheduled": scheduled, "ambiguous": ambiguous, "skipped": skipped}


__all__ = ["event_id", "parse_when", "sync"]
