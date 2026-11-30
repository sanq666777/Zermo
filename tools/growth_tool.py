"""Self-growth writes: WRITING.md corrections, SOUL.md lessons, example/mistake cards.

The background review fork is the main caller, but the agent may also use it when the
user explicitly asks it to remember a style rule or save an example. All writes are
atomic, backed up, scanned for prompt injection, and bounded (one personality line per
day; examples go through the Markdown card library).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

from tools.registry import registry

logger = logging.getLogger(__name__)

_WRITING_HEADING = "## 实战区"
_SOUL_HEADING = "## 长出来的东西"
_SOUL_MAX_ENTRIES = 15
_PLACEHOLDER_RE = re.compile(r"^\s*[（(]还没有实战修正|^\s*[（(]暂无")

GROWTH_SCHEMA = {
    "name": "growth_manage",
    "description": (
        "Record durable self-growth from a conversation: a writing/expression correction in "
        "WRITING.md, one personality lesson in SOUL.md, or an example/mistake card. Use it only "
        "when the exchange actually taught something that should change future behavior — not "
        "for one-off task facts (use memory for those)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": [
                "writing", "personality", "example", "example_feedback", "examples_recall", "status"]},
            "content": {"type": "string", "description": "writing/personality: one concrete rule or lesson"},
            "old_text": {"type": "string", "description": "writing: existing line to replace, if correcting one"},
            "bucket": {"type": "string", "enum": ["own", "mistakes"], "default": "own"},
            "domain": {"type": "string"},
            "scene": {"type": "string"},
            "problem": {"type": "string"},
            "anti": {"type": "string"},
            "example": {"type": "string"},
            "why": {"type": "string"},
            "alternative": {"type": "string"},
            "switch": {"type": "string"},
            "pitfall": {"type": "string"},
            "result": {"type": "string"},
            "boundary": {"type": "string"},
            "source": {"type": "string"},
            "license": {"type": "string"},
            "uid": {"type": "string", "description": "example_feedback: card uid from examples_recall"},
            "verdict": {"type": "string", "enum": ["helpful", "unhelpful"]},
            "query": {"type": "string", "description": "examples_recall: scenario or task"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["action"],
    },
}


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


def _write_writing(home: Path, content: str, old_text: str) -> dict[str, Any]:
    content = (content or "").strip()
    if not content:
        return {"success": False, "error": "writing 需要一个具体规则（content）。"}
    if threat := _scan(content):
        return {"success": False, "error": f"内容被安全扫描拦下：{threat}"}
    path = home / "WRITING.md"
    text = path.read_text(encoding="utf-8-sig") if path.exists() else (
        "# 写作与表达手册\n\n## 写作心法（散文）\n\n把话说得像自己在想事情，而不是在交作业。\n\n"
        "## 实战区\n\n")
    _backup(home, path)
    stamp = date.today().isoformat()
    line = content if content.startswith("- ") else f"- [{stamp}] {content}"
    if not old_text:
        # A repeated review pass must not append the same rule again.
        lines = text.splitlines()
        start, end = _section_bounds(lines, _WRITING_HEADING)
        section = "\n".join(lines[start + 1:end]) if start >= 0 else ""
        bare = content[2:].strip() if content.startswith("- ") else content
        if bare and bare in section:
            return {"success": True, "kind": "writing", "preview": _clip(content), "duplicate": True}
    if old_text:
        # Corrections may only touch the 实战区 section; the prose 心法 is the person's
        # own writing and must not be rewritten by a review pass.
        lines = text.splitlines()
        start, end = _section_bounds(lines, _WRITING_HEADING)
        section = "\n".join(lines[start + 1:end]) if start >= 0 else ""
        if start < 0 or section.count(old_text) != 1:
            return {"success": False, "error": (
                "old_text 必须原样匹配且只出现在「实战区」一节里；请先读 WRITING.md 再改，"
                "写作心法（散文）不通过这个工具修改。")}
        lines[start + 1:end] = section.replace(old_text, line, 1).splitlines()
        text = "\n".join(lines).rstrip() + "\n"
    else:
        lines = text.splitlines()
        start, end = _section_bounds(lines, _WRITING_HEADING)
        if start < 0:
            lines.extend(["", _WRITING_HEADING, "", line])
        else:
            body = [ln for ln in lines[start + 1:end] if not _PLACEHOLDER_RE.match(ln)]
            while body and not body[-1].strip():
                body.pop()
            if body:
                body.append(line)
            else:
                body = ["", line, ""]
            if end == len(lines):
                body.append("")
            lines[start + 1:end] = body
        text = "\n".join(lines).rstrip() + "\n"
    _atomic_write(path, text)
    return {"success": True, "kind": "writing", "preview": _clip(content)}


def _write_personality(home: Path, content: str) -> dict[str, Any]:
    content = (content or "").strip()
    if not content:
        return {"success": False, "error": "personality 需要一条具体的成长（content）。"}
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


def _example(args: dict[str, Any], home: Path) -> dict[str, Any]:
    from agent.example_library import ExampleLibrary

    card = {key: args.get(key, "") for key in (
        "scene", "problem", "anti", "example", "why", "alternative", "switch", "pitfall",
        "result", "boundary", "source", "license")}
    card["domain"] = args.get("domain", "")
    result = ExampleLibrary(home).add(card, bucket=args.get("bucket") or "own")
    if not result.get("ok"):
        return {"success": False, "error": result.get("error", "例子写入失败。")}
    return {"success": True, "kind": "example", "id": result.get("id"),
            "path": result.get("path"), "duplicate": result.get("duplicate", False)}


def growth_tool(action: str = "", **kwargs: Any) -> dict[str, Any]:
    home = _home()
    action = (action or "").strip().lower()
    if action in {"writing", "personality", "example", "example_feedback"}:
        from agent.review_signals import writes_blocked

        if writes_blocked():
            return {"success": False, "error": "测试模式，不写入长期记忆", "reason": "test_mode"}
    if action == "writing":
        return _write_writing(home, kwargs.get("content", ""), kwargs.get("old_text", ""))
    if action == "personality":
        return _write_personality(home, kwargs.get("content", ""))
    if action == "example":
        return _example(kwargs, home)
    if action in {"example_feedback", "examples_recall", "status"}:
        from agent.example_library import ExampleLibrary

        library = ExampleLibrary(home)
        if action == "example_feedback":
            result = library.feedback(kwargs.get("uid", ""), kwargs.get("verdict", ""))
        elif action == "examples_recall":
            result = library.recall(kwargs.get("query", ""), domain=kwargs.get("domain", ""),
                                    bucket=kwargs.get("bucket", ""), limit=int(kwargs.get("limit") or 3))
            result = {"success": result.get("ok", False), **result}
        else:
            result = library.status()
            result = {"success": result.get("ok", False), **result}
        return result
    return {"success": False, "error": f"未知 action：{action or '(空)'}"}


def _handler(args: dict[str, Any], **_kwargs: Any) -> str:
    """Registry handlers must return text; the tool's own dict stays for direct callers."""
    return json.dumps(
        growth_tool(action=args.get("action", ""),
                    **{key: value for key, value in args.items() if key != "action"}),
        ensure_ascii=False)


registry.register(
    name="growth_manage",
    toolset="growth",
    schema=GROWTH_SCHEMA,
    handler=_handler,
    emoji="🌱",
)

__all__ = ["GROWTH_SCHEMA", "growth_tool"]
