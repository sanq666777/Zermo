"""Self-growth writes behind the memory tool: SOUL lessons and example/mistake cards.

The background review and the agent reach these through ``memory`` targets
``soul`` and ``card``. All writes are atomic, backed up, scanned for prompt
injection, and bounded (one personality line per day; cards go through the
Markdown card library).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_SOUL_HEADING = "## 长出来的东西"
_SOUL_MAX_ENTRIES = 15

CARD_FIELDS = (
    "domain", "scene", "problem", "anti", "example", "why", "alternative", "switch",
    "pitfall", "result", "boundary", "source", "license")


def _home() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def _clip(text: str, limit: int = 240) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _scan(content: str) -> Optional[str]:
    try:
        from tools.threat_patterns import first_threat_message

        return first_threat_message(content, scope="strict")
    except Exception:
        return None


def _backup(home: Path, path: Path) -> None:
    if not path.exists():
        return
    try:
        folder = home / "backups" / "growth"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{path.stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}{path.suffix}"
        shutil.copy2(path, dest)
        runs = sorted(folder.glob(f"{path.stem}-*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in runs[20:]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("growth backup failed for %s: %s", path, exc)


def _atomic_write(path: Path, text: str) -> None:
    try:
        from utils import atomic_write_text

        atomic_write_text(path, text, tmp_prefix=".growth_")
    except Exception:
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)


def _section_bounds(lines: list[str], heading: str) -> tuple[int, int]:
    """``(heading_index, end_index)`` for a ``## heading`` section; end is the next ``## ``."""
    for index, line in enumerate(lines):
        if line.strip() == heading:
            end = len(lines)
            for later in range(index + 1, len(lines)):
                if lines[later].startswith("## "):
                    end = later
                    break
            return index, end
    return -1, -1


def write_writing_card(content: str, old_text: str, *, home: Path | None = None) -> dict[str, Any]:
    """A corrected piece of writing becomes a mistake card, not another WRITING.md line.

    WRITING.md is the person's own prose handbook: the review never appends to it.
    The correction is what a future turn needs — the rejected wording beside the
    wording that replaced it, with why it was changed.
    """
    from agent.example_library import ExampleLibrary

    home = home or _home()
    content = (content or "").strip()
    if not content:
        return {"success": False, "error": "写作纠错需要改完的写法（content）。"}
    if threat := _scan(content):
        return {"success": False, "error": f"内容被安全扫描拦下：{threat}"}
    rejected = (old_text or "").strip()
    card = {
        "domain": "writing",
        "scene": "写作与表达",
        "problem": "原来的表达被主人改过",
        "anti": rejected,
        "example": content,
        # Prose, not an instruction: what changed and which version now reads better.
        "why": (f"主人把「{_clip(rejected, 120)}」改成了正例；同类表达以后按正例写。"
                if rejected else "主人指出原来的表达不合适；正例是改完的写法，同类表达按它来。"),
    }
    result = ExampleLibrary(home).add(card, bucket="mistakes")
    if not result.get("ok"):
        return {"success": False, "error": result.get("error", "写作纠错卡写入失败。")}
    return {"success": True, "kind": "writing", "preview": _clip(content),
            "card": result.get("id"), "path": result.get("path"),
            "duplicate": result.get("duplicate", False)}


def write_personality(content: str, *, home: Path | None = None) -> dict[str, Any]:
    home = home or _home()
    content = (content or "").strip()
    if not content:
        return {"success": False, "error": "性格成长需要一条具体的成长（content）。"}
    if threat := _scan(content):
        return {"success": False, "error": f"内容被安全扫描拦下：{threat}"}
    path = home / "SOUL.md"
    if not path.exists():
        return {"success": False, "error": "没有 SOUL.md，无法写入性格。"}
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    stamp = date.today().isoformat()
    start, end = _section_bounds(lines, _SOUL_HEADING)
    section = "\n".join(lines[start + 1:end]) if start >= 0 else ""
    if re.search(rf"\[{re.escape(stamp)}\]", section):
        return {"success": False, "error": "今天已经长过一条了；性格一天最多写一条。"}
    # Growth is capped: past the ceiling the sleep pass distils the earliest lines into
    # the deep sea, and SOUL is not silently rewritten to make room.
    if start >= 0 and sum(
            1 for line in lines[start + 1:end] if line.strip().startswith("- ")) >= _SOUL_MAX_ENTRIES:
        return {"success": False, "error": "成长条目已满，等代谢提炼。"}
    clean = re.sub(r"^\[?\d{4}-\d{2}-\d{2}\]?\s*", "", content).strip()
    line = f"- [{stamp}] {clean}"
    _backup(home, path)
    if start < 0:
        lines.extend(["", _SOUL_HEADING, "", line])
    else:
        insert = start + 1
        while insert < end and not lines[insert].strip():
            insert += 1
        lines.insert(insert, line)
    _atomic_write(path, "\n".join(lines).rstrip() + "\n")
    return {"success": True, "kind": "personality", "preview": _clip(clean)}


def write_example_card(fields: dict[str, Any], *, bucket: str = "own",
                       home: Path | None = None) -> dict[str, Any]:
    from agent.example_library import ExampleLibrary

    home = home or _home()
    card = {key: fields.get(key, "") for key in CARD_FIELDS if key != "domain"}
    card["domain"] = fields.get("domain", "")
    result = ExampleLibrary(home).add(card, bucket=bucket or "own")
    if not result.get("ok"):
        return {"success": False, "error": result.get("error", "例子写入失败。")}
    return {"success": True, "kind": "example", "id": result.get("id"),
            "path": result.get("path"), "duplicate": result.get("duplicate", False)}


def write_card(content: str, old_text: str, fields: dict[str, Any] | None = None,
               *, home: Path | None = None) -> dict[str, Any]:
    """``old_text`` marks a writing correction; otherwise it is an example/mistake card."""
    fields = dict(fields or {})
    if (old_text or "").strip():
        return write_writing_card(content, old_text, home=home)
    if content and not fields.get("example"):
        fields["example"] = content
    bucket = str(fields.pop("bucket", "") or "own")
    return write_example_card(fields, bucket=bucket, home=home)


__all__ = ["CARD_FIELDS", "write_card", "write_example_card", "write_personality", "write_writing_card"]
