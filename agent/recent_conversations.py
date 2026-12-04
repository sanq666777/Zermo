"""最近的对话：新开一个对话时，让 agent 知道它和主人在别的对话里刚聊过什么。

新开对话往往只是上一个聊天框太长了，不是换了一个人。没有这一块，模型只看得到当前对话，
主人问过三次的事它以为是第一次，问“上次聊了什么”它也要先去搜。这里在会话开始时读一次
本 profile 自己的 state.db（只读），把最近几次对话的标题、主人开头问了什么、自己最后答了
什么压成几行，放进系统提示词的 volatile 层；同一会话内不变，不破坏提示词缓存。

只读自己的会话库：Hermes 看不到 Zero 的对话，反之亦然（各自的聊天记录互不可见）。
定时任务、隐藏的 Bot Chat、没有消息的空记录不算。
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

MAX_SESSIONS = 6
MAX_AGE_DAYS = 14
LINE_CHARS = 70
SIMILAR = 0.6

_SKIP_SOURCES = {"cron", "tool", "kanban", "subagent", "delegate", "background_review"}


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"<[^>]+>[\s\S]*?</[^>]+>", " ", text or "")  # drop injected blocks (memory-context …)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _content_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    return ""


def _when(ts: Optional[float]) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def recent_conversations_block(home: str | Path | None, current_session_id: str | None) -> str:
    """The block for ``home``'s own recent conversations, or "" when there are none."""
    if home is None:
        return ""
    db_path = Path(home) / "state.db"
    if not db_path.is_file():
        return ""
    cutoff = time.time() - MAX_AGE_DAYS * 86400
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return ""
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, title, source, started_at, last_activity_at, message_count FROM sessions "
            "WHERE COALESCE(hidden, 0) = 0 AND COALESCE(message_count, 0) > 0 "
            "AND parent_session_id IS NULL AND COALESCE(last_activity_at, started_at, 0) >= ? "
            "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT ?",
            (cutoff, MAX_SESSIONS * 3),
        ).fetchall()
        picked = []
        for row in rows:
            if row["id"] == current_session_id or (row["source"] or "") in _SKIP_SOURCES:
                continue
            msgs = conn.execute(
                "SELECT role, content FROM messages WHERE session_id = ? AND role IN ('user','assistant') "
                "AND COALESCE(active, 1) = 1 ORDER BY id",
                (row["id"],),
            ).fetchall()
            users = [_content_text(m["content"]) for m in msgs if m["role"] == "user"]
            answers = [_content_text(m["content"]) for m in msgs if m["role"] == "assistant" and _content_text(m["content"]).strip()]
            if not users:
                continue
            picked.append({
                "title": (row["title"] or "").strip(),
                "when": _when(row["last_activity_at"] or row["started_at"]),
                "first": _clip(users[0], LINE_CHARS),
                "last_answer": _clip(answers[-1], LINE_CHARS) if answers else "",
                "turns": len(users),
            })
            if len(picked) >= MAX_SESSIONS:
                break
    except sqlite3.Error as exc:
        logger.debug("recent conversations read failed: %s", exc)
        return ""
    finally:
        conn.close()
    if not picked:
        return ""

    # The same ask opened several conversations: say so, so it is not treated as new.
    from agent.memory_index import similarity

    repeats: list[str] = []
    seen: list[tuple[str, int]] = []
    for item in picked:
        for index, (text, count) in enumerate(seen):
            if similarity(text, item["first"]) >= SIMILAR:
                seen[index] = (text, count + 1)
                break
        else:
            seen.append((item["first"], 1))
    for text, count in seen:
        if count >= 2:
            repeats.append(f"「{text}」在 {count} 个对话里都问过")

    lines = [
        "## 最近的对话（你和主人在别的对话里聊过的，新的在上）",
        "新开对话通常只是上一个聊天框太长了，不是换了人：该接上就直接接上，不用等主人提醒；"
        "同一件事问了好几次就是还没解决或还在意，留意到并据此回应。只在和这次有关时提起。",
    ]
    for item in picked:
        head = f"- {item['when']}「{item['title'] or item['first']}」{item['turns']} 轮：主人问“{item['first']}”"
        if item["last_answer"]:
            head += f"，你最后答“{item['last_answer']}”"
        lines.append(head)
    if repeats:
        lines.append("反复出现：" + "；".join(repeats) + "。")
    text = "\n".join(lines)
    logger.info("[recent-chats] sessions=%d repeats=%d chars=%d", len(picked), len(repeats), len(text))
    return text


__all__ = ["recent_conversations_block"]
