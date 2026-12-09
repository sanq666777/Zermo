"""Unfinished work that outlives the conversation it started in.

A new conversation starts with memory and a short digest of recent chats, nothing else. Work that
stops halfway — "restart, then open a new chat to verify", "I'll retry later", "log in and tell
me", or a long task the owner leaves for a fresh chat because the old one got crowded — survives
only if it is written down. The store is ``<home>/zermo-mind/open_work.json``; every new
conversation reads it first, and an item is closed once the work is done or dropped.

Writes come from two places: the model itself (the ``open_work`` tool), and a small review after
the turns most likely to leave something open (a hand-off reply, a crowded conversation every few
turns, the first turn of a chat while items exist), run off the turn thread so it never delays
the reply.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

STORE_NAME = "open_work.json"
MAX_ITEMS = 12
ITEM_CHARS = 700

# Words that mark a hand-off or a deferral at the end of a reply. Matching only the ending keeps a
# long explanation that merely mentions "restart" in passing from triggering a review.
_HANDOFF_RE = re.compile(
    r"(新开(一个)?对话|重新开(一个)?对话|开个新对话|换(个|到|一个)?(新)?对话|新对话|重启(之?后|一下|完)|重开(应用|一下)|"
    r"(你|主人)?(确认|弄|搞|做|看|试)(好|完)(了|后|之后)?(再)?(告诉|回来|找|跟)我|"
    r"回来(告诉|跟|找)我|告诉我(结果|一声)|等你(确认|回来|的消息|测|试|看)|你(先)?去(试|测|看|登录|重启|确认|点)|"
    r"确认(一下)?后(我|再)|过一(会|阵|会儿)(我|再)|稍后(我|再)|下次(再|我)|待会(我|再)|"
    r"验证(一下)?(结果|是否|有没有)|你那边(试|测|看))"
)
_TAIL_CHARS = 400

CROWDED_TURNS = 20
CROWDED_MESSAGES = 120
SNAPSHOT_EVERY_TURNS = 4

TOOL_SCHEMA = {
    "name": "open_work",
    "description": (
        "Unfinished work that must survive into later conversations. Use it when a task stops "
        "before it is done: you asked the owner to do something and come back (restart, test, log "
        "in, check a result), you said you will continue or retry later, it is blocked on them or "
        "an outside service, or a long task is still in progress. Each new conversation shows these "
        "first, so write each item so a fresh conversation with none of this context can act on "
        "it: the task, where it stands, what it waits on, the next step (paths, names, commands "
        "when they matter). Keep one item per task: 'update' it instead of adding another. "
        "'close' it as soon as the work is done or the owner drops it, or every later chat keeps "
        "pulling back to finished work."),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "update", "close", "list"]},
            "id": {"type": "string", "description": "Item id for update/close (from list or the prompt)."},
            "text": {"type": "string", "description": "add/update: the full item text (under ~600 chars)."},
        },
        "required": ["action"],
    },
}


def _store(data_dir: Path) -> Path:
    return data_dir / STORE_NAME


def load(data_dir: Optional[Path]) -> list[dict[str, Any]]:
    if data_dir is None:
        return []
    try:
        items = json.loads(_store(data_dir).read_text(encoding="utf-8"))
        return [i for i in items if isinstance(i, dict) and i.get("text")] if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


_lock = threading.Lock()


def _save(data_dir: Path, items: list[dict[str, Any]]) -> None:
    path = _store(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-MAX_ITEMS:], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def apply(data_dir: Optional[Path], action: str, *, item_id: str = "", text: str = "",
          session_id: str = "") -> dict[str, Any]:
    """One add/update/close/list on the store; returns a JSON-able result."""
    if data_dir is None:
        return {"success": False, "error": "no profile home"}
    action = (action or "").strip().lower()
    text = " ".join(str(text or "").split())[:ITEM_CHARS]
    with _lock:
        items = load(data_dir)
        if action == "list":
            return {"success": True, "items": items}
        if action == "add":
            if not text:
                return {"success": False, "error": "text is required"}
            item = {"id": uuid.uuid4().hex[:8], "text": text, "updated": time.time(), "session": session_id[:40]}
            items.append(item)
            _save(data_dir, items)
            logger.info("[open-work] add %s: %s", item["id"], text[:80])
            return {"success": True, "id": item["id"]}
        target = next((i for i in items if i.get("id") == item_id), None)
        if target is None:
            return {"success": False, "error": f"no open item {item_id!r}", "items": items}
        if action == "update":
            if not text:
                return {"success": False, "error": "text is required"}
            target.update(text=text, updated=time.time(), session=session_id[:40])
            _save(data_dir, items)
            logger.info("[open-work] update %s: %s", item_id, text[:80])
            return {"success": True, "id": item_id}
        if action == "close":
            _save(data_dir, [i for i in items if i.get("id") != item_id])
            logger.info("[open-work] close %s", item_id)
            return {"success": True, "id": item_id, "closed": True}
    return {"success": False, "error": f"unknown action {action!r}"}


OPEN_SECTION_INTRO = (
    "## 还没做完的事\n"
    "不管是在哪个对话里开始的，都还算数。主人回来只说一句“验证”“继续”“好了”“接着来”，多半就是指这里。"
    "先接着这里办；办完了、或者主人说不用了，就用 `open_work` 把那一条 close 掉，不然下次还会当成没做完。")


def render_block(data_dir: Optional[Path]) -> str:
    items = load(data_dir)
    if not items:
        return ""
    lines = [OPEN_SECTION_INTRO]
    for item in items[-MAX_ITEMS:]:
        when = time.strftime("%m-%d %H:%M", time.localtime(float(item.get("updated") or 0)))
        lines.append(f"- [{item.get('id')} · {when}] {item.get('text')}")
    return "\n".join(lines)


def reply_hands_off(text: Any) -> bool:
    return isinstance(text, str) and bool(_HANDOFF_RE.search(text[-_TAIL_CHARS:]))


def review_due(state: Any, assistant_text: str, data_dir: Optional[Path]) -> str:
    """Why this turn's ending should be reviewed for unfinished work ("" = not due)."""
    turns = int(getattr(state, "turns", 0) or 0)
    if reply_hands_off(assistant_text):
        return "handoff"
    crowded = turns >= CROWDED_TURNS or int(getattr(state, "messages", 0) or 0) >= CROWDED_MESSAGES
    if crowded and turns - int(getattr(state, "last_snapshot_turn", -SNAPSHOT_EVERY_TURNS)) >= SNAPSHOT_EVERY_TURNS:
        state.last_snapshot_turn = turns
        return "crowded-snapshot"
    if turns <= 1 and load(data_dir):
        return "first-turn-open"
    return ""


_REVIEW_SYSTEM = (
    "你负责记“还没做完的事”。下面是一段对话最近的几轮，以及当前记着的未完成事项。"
    "判断这段对话结束时有没有事情还没做完：主人要去做什么再回来（重启、测试、登录、确认结果）、"
    "助手答应稍后继续或重试、卡在主人或外部服务上、或者一个长任务还在进行。"
    "有，就记一条，写成一个完全没看过这段对话的人也能接着办的样子：任务是什么、做到哪、在等什么、下一步（要紧的路径、名字、命令写上），600 字以内；"
    "同一件事已经有条目就更新那一条，不要新增第二条。对话里已经做完、或主人说不用了的条目，关掉。没什么要改的，就返回空列表。"
    "对话很长、任务还在进行时，把现有条目更新成任务快照：主人要的目标、已经做完的、试过但排除的和原因、现在卡在哪、下一步。"
    "只输出 JSON：{\"ops\": [{\"action\": \"add\"|\"update\"|\"close\", \"id\": \"...\", \"text\": \"...\"}]}"
)


def _transcript(messages: Optional[list], limit_chars: int = 6000) -> str:
    rows: list[str] = []
    for m in (messages or [])[-24:]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        content = m.get("content")
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        text = " ".join(str(content or "").split())
        if not text:
            continue
        rows.append(("主人：" if m["role"] == "user" else "助手：") + text[:900])
    joined = "\n".join(rows)
    return joined[-limit_chars:]


def run_review(data_dir: Path, messages: Optional[list], *, reason: str, session_id: str) -> None:
    """Ask the model what to add/update/close, then apply it. Runs on a worker thread."""
    from .llm import complete_text

    current = load(data_dir)
    listing = "\n".join(f"- {i['id']}: {i['text']}" for i in current) or "（目前没有）"
    raw = complete_text(
        purpose="zermo-mind.open-work",
        messages=[
            {"role": "system", "content": _REVIEW_SYSTEM},
            {"role": "user", "content": f"触发原因：{reason}\n\n当前条目：\n{listing}\n\n最近的对话：\n{_transcript(messages)}"},
        ],
        temperature=0.1,
        max_tokens=700,
    )
    match = re.search(r"\{[\s\S]*\}", raw or "")
    if not match:
        logger.info("[open-work] review %s: no usable reply", reason)
        return
    try:
        ops = (json.loads(match.group(0)) or {}).get("ops") or []
    except ValueError:
        logger.info("[open-work] review %s: reply was not JSON", reason)
        return
    known = {i["id"] for i in current}
    applied = 0
    for op in ops[:6]:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "")
        item_id = str(op.get("id") or "")
        if action in ("update", "close") and item_id not in known:
            continue
        result = apply(data_dir, action, item_id=item_id, text=str(op.get("text") or ""), session_id=session_id)
        applied += bool(result.get("success"))
    logger.info("[open-work] review %s: %d op(s) applied", reason, applied)


__all__ = ["TOOL_SCHEMA", "apply", "load", "render_block", "review_due", "run_review", "reply_hands_off"]
