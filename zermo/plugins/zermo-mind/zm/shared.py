"""Shared layer for every bot on this install: roster, coordination notes, shared rules.

Files live in ``<root HERMES_HOME>/shared/`` (BOTS.md, RULES.md, notes/<bot>.md), the same layout the
old Zermo used, so existing data carries over. This module only reads them into the prompt and
appends a bot's own note; the owner edits RULES.md, and every bot writes only its own notes file.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Optional

SHARED_DIRNAME = "shared"
_ROSTER_LIMIT = 1600
_RULES_LIMIT = 900
_NOTE_EACH, _NOTES_TOTAL = 900, 1100

NOTE_SCHEMA = {
    "name": "shared_note",
    "description": (
        "Leave a hand-off note in your own lane of the shared notes every bot can read: what you did for "
        "another bot or need from it, in a sentence or two. Notes are read by the other bots at the start of "
        "their next chat; you cannot edit another bot's notes, the roster, or the shared rules."),
    "parameters": {"type": "object", "properties": {"text": {"type": "string"}, "topic": {"type": "string"}},
                   "required": ["text"]},
}


def _root(home: Optional[Path]) -> Optional[Path]:
    if home is None:
        return None
    home = Path(home)
    return home.parent.parent if home.parent.name == "profiles" else home


def _bot_name(home: Path) -> str:
    return home.name if home.parent.name == "profiles" else "hermes"


def _read(path: Path, limit: int, *, tail: bool = False) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    if len(text) <= limit:
        return text
    return ("…" + text[-limit:]) if tail else (text[:limit] + "…")


def _without_quoted_lines(text: str) -> str:
    return "\n".join(line for line in (text or "").splitlines() if not line.lstrip().startswith(">"))


def context_block(home: Optional[Path]) -> str:
    root = _root(home)
    if root is None:
        return ""
    shared = root / SHARED_DIRNAME
    if not shared.is_dir():
        return ""
    roster = _without_quoted_lines(_read(shared / "BOTS.md", _ROSTER_LIMIT)).strip()
    rules = _read(shared / "RULES.md", _RULES_LIMIT).strip()
    notes_dir = shared / "notes"
    chunks: list[str] = []
    if notes_dir.is_dir():
        files = sorted((p for p in notes_dir.glob("*.md") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)[:6]
        for path in files:
            text = _read(path, _NOTE_EACH, tail=True).strip()
            if text:
                chunks.append(f"### {path.stem}\n{text}")
    notes = "\n\n".join(chunks)
    if len(notes) > _NOTES_TOTAL:
        notes = "…（只显示最近的部分）\n" + notes[-_NOTES_TOTAL:]
    if not (roster or rules or notes):
        return ""
    parts = ["## 共享记忆（所有机器人共用）",
             f"当前机器人：`{_bot_name(Path(home))}`。名册说明谁负责什么，笔记是彼此留的话，规矩是主人定的共识。"]
    if roster:
        parts += ["", "### 机器人名册", roster]
    if notes:
        parts += ["", "### 最近的对接笔记", notes]
    if rules:
        parts += ["", "### 共享规矩", rules]
    parts += ["", "给别的机器人留话用 `shared_note`；不能改别的机器人的记忆、名册和规矩。"]
    return "\n".join(parts)


def add_note(home: Optional[Path], text: str, *, topic: str = "") -> dict[str, Any]:
    root = _root(home)
    text = " ".join((text or "").split())
    if root is None or not text:
        return {"success": False, "error": "text is required"}
    if len(text) > 800:
        text = text[:799] + "…"
    notes = root / SHARED_DIRNAME / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_-]", "_", _bot_name(Path(home)))
    stamp = time.strftime("%Y-%m-%d %H:%M")
    line = f"- {stamp}" + (f"〔{topic.strip()[:20]}〕" if topic.strip() else "") + f" {text}\n"
    with (notes / f"{name}.md").open("a", encoding="utf-8") as handle:
        handle.write(line)
    return {"success": True, "note": line.strip()}
