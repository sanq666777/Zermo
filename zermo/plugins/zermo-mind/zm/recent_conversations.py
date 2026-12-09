"""最近的对话：新开一个对话时，让 agent 知道它和主人在别的对话里刚聊过什么。

新开对话往往只是上一个聊天框太长了，不是换了一个人。没有这一块，模型只看得到当前对话，
主人问过三次的事它以为是第一次，问“上次聊了什么”它也要先去搜。这里在会话开始时读一次
本 profile 自己的 state.db（只读），把最近几次对话的标题、主人开头问了什么、自己最后答了
什么压成几行，放进系统提示词的 volatile 层；同一会话内不变，不破坏提示词缓存。

只读自己的会话库：每个机器人只看得到自己的对话。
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

# oneshot = scripted `hermes chat -q` runs (tests, other tools driving the CLI), not the owner talking.
_SKIP_SOURCES = {"cron", "tool", "kanban", "subagent", "delegate", "background_review", "oneshot"}

# Where the last conversation left off is what a bare "验证" / "继续" in a new chat refers to,
# and that hand-off sits at the END of the last reply ("重启后新开对话来验证"), so the newest
# conversation keeps its last asks and the tail of its last answer instead of a 70-char head.
HANDOFF_WINDOW_S = 72 * 3600
HANDOFF_ASKS = 8
HANDOFF_ASK_CHARS = 120
HANDOFF_TAIL_CHARS = 600
# A conversation this long was most likely left because it got crowded, not because the topic changed.
LONG_CHAT_TURNS = 15
LONG_CHAT_MESSAGES = 80  # tool calls and results count: a 10-ask chat can still fill the window

# Turns stored with role=user that the owner did not type: compaction summaries and
# background-process / runtime notices.
_INJECTED_PREFIXES = ("[CONTEXT COMPACTION", "[IMPORTANT:", "[SYSTEM", "[System", "[INTERNAL", "[Background process", "[Cross-session", "[Subagent", "[Note:", "[Process ")


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"<[^>]+>[\s\S]*?</[^>]+>", " ", text or "")  # drop injected blocks (memory-context …)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _content_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    return ""


def _owner_text(raw: Any) -> str:
    """The owner's own words in a user turn, or "" for injected notices."""
    text = _content_text(raw).strip()
    if text.startswith("[OUT-OF-BAND USER MESSAGE"):
        text = re.sub(r"^\[OUT-OF-BAND USER MESSAGE[^\]]*\]\s*", "", text)
        text = re.sub(r"\s*\[/OUT-OF-BAND USER MESSAGE\]\s*$", "", text)
    if text.startswith(_INJECTED_PREFIXES):
        return ""
    return text


def _tail(text: str, limit: int) -> str:
    """The end of ``text``, starting at a sentence or line boundary when one is near."""
    text = re.sub(r"<[^>]+>[\s\S]*?</[^>]+>", " ", text or "")
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= limit:
        return re.sub(r"\s+", " ", text)
    cut = text[-limit:]
    match = re.search(r"[。！？!?\n]", cut[: limit // 3])
    if match:
        cut = cut[match.end():]
    return "…" + re.sub(r"\s+", " ", cut).strip()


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
            users = [t for t in (_owner_text(m["content"]) for m in msgs if m["role"] == "user") if t]
            answers = [_content_text(m["content"]) for m in msgs if m["role"] == "assistant" and _content_text(m["content"]).strip()]
            if not users:
                continue
            item = {
                "title": (row["title"] or "").strip(),
                "when": _when(row["last_activity_at"] or row["started_at"]),
                "first": _clip(users[0], LINE_CHARS),
                "last_answer": _clip(answers[-1], LINE_CHARS) if answers else "",
                "turns": len(users),
                "messages": int(row["message_count"] or 0),
            }
            ended = float(row["last_activity_at"] or row["started_at"] or 0)
            if not picked and time.time() - ended <= HANDOFF_WINDOW_S:
                item["goal"] = _clip(users[0], HANDOFF_ASK_CHARS * 2)
                item["recent_asks"] = [_clip(t, HANDOFF_ASK_CHARS) for t in users[-HANDOFF_ASKS:]]
                item["answer_tail"] = _tail(answers[-1], HANDOFF_TAIL_CHARS) if answers else ""
            picked.append(item)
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
    from .memory_index import similarity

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
    newest = picked[0]
    if newest.get("recent_asks") or newest.get("answer_tail"):
        crowded = newest["turns"] >= LONG_CHAT_TURNS or newest["messages"] >= LONG_CHAT_MESSAGES
        lines.append(
            f"### 上一个对话停在哪里（{newest['when']}「{newest['title'] or newest['first']}」，{newest['turns']} 轮）\n"
            + ("那个对话已经很长，主人多半是嫌它太挤才新开的：这是同一件事的延续，不是新话题。"
               "那边的目标、做到哪、卡在哪，当成你已经知道的事接着干；记忆里“还没做完的事”是那边的任务快照，先看它。\n"
               if crowded else "")
            + "主人新开对话时如果只说了一两个字（“验证”“继续”“好了”“结果呢”），多半指的就是这里没做完的事："
            "你结尾让他做的、你答应接着做的、等他回来确认的。先按这里接上去做。"
            "这里和记忆里“还没做完的事”都对不上时，先用 session_search 搜一下之前的对话再决定，"
            "让主人重讲一遍是最后一步——他已经讲过了。"
        )
        if newest.get("goal") and newest["turns"] > HANDOFF_ASKS:
            lines.append(f"那个对话开头主人要的：“{newest['goal']}”")
        if newest.get("recent_asks"):
            lines.append("主人最后几句（从早到晚）：" + " / ".join(f"“{t}”" for t in newest["recent_asks"]))
        if newest.get("answer_tail"):
            lines.append(f"你最后一条回复的结尾：“{newest['answer_tail']}”")
        lines.append("### 更早的对话")
    for item in picked[1:] if (newest.get("recent_asks") or newest.get("answer_tail")) else picked:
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
