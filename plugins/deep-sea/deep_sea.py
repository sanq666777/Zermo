"""Zero 深海记忆引擎。

设计目标只有一条：记忆必须有进有出。
- 完整对话压缩后沉入深海（gzip 全文 + 一条可检索摘要），不占日常上下文；
- 夜里/空闲时把新对话提纯成事实，合并进 MEMORY.md / USER.md；
- 记忆文件到上限时，先炼后删：合并、改写、淘汰，删之前把原文留档；
- 深海自己也有上限，低价值的旧条目会被清掉，不让它变成第二个胖子。
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

ENTRY_DELIMITER = "\n§\n"
PROTECTED_PREFIXES = ("[钉]", "[核心]", "[钉死]", "[不可删]")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "interval_hours": 4,
    "min_idle_hours": 0.5,
    "max_episodes": 5000,
    "retention_days": 60,
    "prune_sessions": True,
    "prune_requires_archived": False,
    "vacuum_after_prune": True,
    "backup_before_prune": True,
    "distill_threshold": 0.80,
    "max_summary_chars": 24000,
    "keep_salience": 0.85,
    "max_facts_per_cycle": 30,
}

_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "kind": {"type": "string", "enum": ["decision", "relationship", "method", "event", "routine"]},
        "salience": {"type": "number"},
        "quotes": {"type": "array", "items": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}},
        "memory_candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "scope": {"type": "string", "enum": ["memory", "user"]},
                    "importance": {"type": "number"},
                },
                "required": ["text", "scope", "importance"],
            },
        },
    },
    "required": ["title", "summary", "kind", "salience", "quotes", "tags", "memory_candidates"],
}

_MEMORY_SCHEMA = {
    "type": "object",
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "integer"}},
                    "reason": {"type": "string"},
                },
                "required": ["text", "sources"],
            },
        }
    },
    "required": ["entries"],
}


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _fit_text(text: str, cap: int) -> str:
    text = text or ""
    if len(text) <= cap:
        return text
    head = text[:1800]
    tail = text[-(cap - 1800):]
    return head + "\n…[中间省略]…\n" + tail


def _fmt_ts(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "-"


def _tokens(text: str) -> set[str]:
    """A rough meaning fingerprint: latin words + CJK bigrams.

    Enough to notice "他以前说发布用 A" vs "他说发布改用 B" as the same slot,
    without pretending to be an embedding model."""
    norm = _norm(text)
    words = set(re.findall(r"[a-z0-9]{2,}", norm))
    cjk = "".join(re.findall(r"[一-鿿]", norm))
    grams = {cjk[i:i + 2] for i in range(len(cjk) - 1)}
    return words | grams


class DeepSeaEngine:
    def __init__(self, ctx: Any, home: Optional[Path] = None) -> None:
        self.ctx = ctx
        self.home = Path(home or get_hermes_home())
        self.root = self.home / "deep-sea"
        self.db_path = self.root / "deep-sea.db"
        self.state_db = self.home / "state.db"
        self.transcripts = self.root / "transcripts"
        self.reports = self.root / "reports"
        self.backups = self.root / "backups"
        self.queue_path = self.root / "queue.jsonl"
        self.config_path = self.root / "config.json"
        self.last_run_path = self.root / "last_run.json"
        self._init_lock = threading.Lock()
        self._ready = False
        self._config: dict[str, Any] = self._load_config()

    # ── 基础 ──────────────────────────────────────────────────────────────

    def ensure(self) -> None:
        if self._ready:
            return
        with self._init_lock:
            if self._ready:
                return
            for d in (self.root, self.transcripts, self.reports, self.backups):
                d.mkdir(parents=True, exist_ok=True)
            self._config = self._load_config()
            if not self.config_path.exists():
                self._atomic_write(self.config_path, json.dumps(self._config, ensure_ascii=False, indent=2) + "\n")
            conn = self._db()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS episodes (
                        id TEXT PRIMARY KEY,
                        session_id TEXT UNIQUE,
                        title TEXT NOT NULL DEFAULT '',
                        started_at REAL,
                        ended_at REAL,
                        kind TEXT NOT NULL DEFAULT 'event',
                        salience REAL NOT NULL DEFAULT 0.3,
                        summary TEXT NOT NULL DEFAULT '',
                        quotes TEXT NOT NULL DEFAULT '[]',
                        tags TEXT NOT NULL DEFAULT '[]',
                        transcript TEXT,
                        transcript_sha256 TEXT,
                        message_count INTEGER NOT NULL DEFAULT 0,
                        tokens INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_episodes_time ON episodes(started_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_episodes_salience ON episodes(salience DESC);
                    CREATE TABLE IF NOT EXISTS facts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        episode_id TEXT NOT NULL,
                        text TEXT NOT NULL,
                        scope TEXT NOT NULL DEFAULT 'memory',
                        importance REAL NOT NULL DEFAULT 0.5,
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_facts_status ON facts(status, importance DESC);
                    CREATE TABLE IF NOT EXISTS ledger (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts REAL NOT NULL,
                        action TEXT NOT NULL,
                        target TEXT,
                        detail TEXT
                    );
                    CREATE TABLE IF NOT EXISTS memory_archive (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts REAL NOT NULL,
                        target TEXT NOT NULL,
                        text TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        sources TEXT
                    );
                    CREATE TABLE IF NOT EXISTS meta (
                        key TEXT PRIMARY KEY,
                        value TEXT
                    );
                    -- 全文索引：trigram 才能搜中文短语（“发布”不要求整句命中）。
                    -- episode 的 id 是文本，所以两张索引都自己带 id 列、由触发器维护。
                    CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
                        fact_id UNINDEXED, text, tokenize='trigram'
                    );
                    CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
                        episode_id UNINDEXED, title, summary, quotes, tags, tokenize='trigram'
                    );
                    CREATE TRIGGER IF NOT EXISTS facts_fts_ai AFTER INSERT ON facts BEGIN
                        INSERT INTO facts_fts(fact_id, text) VALUES (new.id, new.text);
                    END;
                    CREATE TRIGGER IF NOT EXISTS facts_fts_ad AFTER DELETE ON facts BEGIN
                        DELETE FROM facts_fts WHERE fact_id = old.id;
                    END;
                    CREATE TRIGGER IF NOT EXISTS facts_fts_au AFTER UPDATE OF text ON facts BEGIN
                        DELETE FROM facts_fts WHERE fact_id = old.id;
                        INSERT INTO facts_fts(fact_id, text) VALUES (new.id, new.text);
                    END;
                    CREATE TRIGGER IF NOT EXISTS episodes_fts_ai AFTER INSERT ON episodes BEGIN
                        INSERT INTO episodes_fts(episode_id, title, summary, quotes, tags)
                        VALUES (new.id, new.title, new.summary, new.quotes, new.tags);
                    END;
                    CREATE TRIGGER IF NOT EXISTS episodes_fts_ad AFTER DELETE ON episodes BEGIN
                        DELETE FROM episodes_fts WHERE episode_id = old.id;
                    END;
                    CREATE TRIGGER IF NOT EXISTS episodes_fts_au AFTER UPDATE ON episodes BEGIN
                        DELETE FROM episodes_fts WHERE episode_id = old.id;
                        INSERT INTO episodes_fts(episode_id, title, summary, quotes, tags)
                        VALUES (new.id, new.title, new.summary, new.quotes, new.tags);
                    END;
                    """
                )
                # 老库首次升级：把已有行灌进索引，只做一次。
                if conn.execute("SELECT 1 FROM meta WHERE key='fts_version'").fetchone() is None:
                    conn.execute("DELETE FROM facts_fts")
                    conn.execute("INSERT INTO facts_fts(fact_id, text) SELECT id, text FROM facts")
                    conn.execute("DELETE FROM episodes_fts")
                    conn.execute(
                        "INSERT INTO episodes_fts(episode_id, title, summary, quotes, tags) "
                        "SELECT id, title, summary, quotes, tags FROM episodes"
                    )
                    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('fts_version', '1')")
                conn.commit()
            finally:
                conn.close()
            self._ready = True

    def _load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULTS)
        try:
            if self.config_path.exists():
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except Exception as exc:
            logger.warning("deep-sea: bad config.json: %s", exc)
        return cfg

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _state_ro(self) -> Optional[sqlite3.Connection]:
        if not self.state_db.exists():
            return None
        try:
            conn = sqlite3.connect(self.state_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
            conn.row_factory = sqlite3.Row
            return conn
        except Exception:
            return None

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    @contextlib.contextmanager
    def _file_lock(self, path: Path):
        lock_path = path.with_suffix(path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except Exception:
                pass
            os.close(fd)

    def _ledger(self, conn: sqlite3.Connection, action: str, target: str = "", detail: Any = None) -> None:
        try:
            conn.execute(
                "INSERT INTO ledger(ts, action, target, detail) VALUES(?,?,?,?)",
                (time.time(), action, target, _clip(_as_text(json.dumps(detail, ensure_ascii=False) if detail is not None else ""), 4000)),
            )
        except Exception:
            pass

    def _redact(self, text: str) -> str:
        try:
            from agent.redact import redact_sensitive_text

            return redact_sensitive_text(text, force=True)
        except Exception:
            return re.sub(
                r"(?i)(sk-[a-z0-9_-]{12,}|bearer\s+[a-z0-9._-]{12,}|api[_-]?key\s*[:=]\s*\S+)",
                "[REDACTED]",
                text or "",
            )

    # ── 队列 ──────────────────────────────────────────────────────────────

    def _queue_add(self, session_id: str, reason: str = "session_end") -> None:
        if not session_id:
            return
        line = json.dumps({"session_id": session_id, "queued_at": time.time(), "reason": reason}, ensure_ascii=False) + "\n"
        fd = os.open(self.queue_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)

    def _queue_list(self) -> list[str]:
        if not self.queue_path.exists():
            return []
        out, seen = [], set()
        try:
            for line in self.queue_path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    sid = str(json.loads(line).get("session_id") or "")
                except Exception:
                    continue
                if sid and sid not in seen:
                    seen.add(sid)
                    out.append(sid)
        except Exception:
            pass
        return out

    def _queue_remove(self, session_id: str) -> None:
        if not session_id or not self.queue_path.exists():
            return
        with self._file_lock(self.queue_path):
            keep = []
            try:
                for line in self.queue_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        if str(json.loads(line).get("session_id") or "") != session_id:
                            keep.append(line)
                    except Exception:
                        continue
            except Exception:
                return
            self._atomic_write(self.queue_path, "\n".join(keep) + ("\n" if keep else ""))

    # ── 会话 → 深海 ────────────────────────────────────────────────────────

    def _pick_sessions(self, limit: int) -> list[str]:
        conn = self._state_ro()
        if conn is None:
            return self._queue_list()[:limit]
        try:
            picked: list[str] = []
            for sid in self._queue_list():
                if sid not in picked:
                    picked.append(sid)
                if len(picked) >= limit:
                    return picked
            deep = self._db()
            try:
                known = {r[0] for r in deep.execute("SELECT session_id FROM episodes")}
            finally:
                deep.close()
            now = time.time()
            rows = conn.execute(
                """
                SELECT id FROM sessions
                WHERE COALESCE(message_count,0) > 0
                  AND (ended_at IS NOT NULL OR COALESCE(last_activity_at, ended_at, started_at) < ?)
                ORDER BY COALESCE(last_activity_at, ended_at, started_at) DESC
                LIMIT 80
                """,
                (now - 120,),
            ).fetchall()
            for row in rows:
                sid = str(row["id"])
                if sid not in known and sid not in picked:
                    picked.append(sid)
                if len(picked) >= limit:
                    break
            return picked
        finally:
            conn.close()

    def _ingest(self, max_sessions: int) -> dict[str, Any]:
        self.ensure()
        stats = {"processed": 0, "episodes": 0, "skipped": 0, "failed": 0, "errors": []}
        for sid in self._pick_sessions(max(1, min(int(max_sessions), 10))):
            try:
                res = self._ingest_session(sid)
                stats["processed"] += 1
                if res.get("status") == "episode":
                    stats["episodes"] += 1
                else:
                    stats["skipped"] += 1
            except Exception as exc:
                stats["failed"] += 1
                stats["errors"].append(f"{sid[:12]}: {type(exc).__name__}: {_clip(str(exc), 200)}")
                logger.warning("deep-sea: ingest %s failed: %s", sid, exc)
        return stats

    def _ingest_session(self, session_id: str) -> dict[str, Any]:
        state = self._state_ro()
        if state is None:
            return {"status": "no-state"}
        try:
            sess = state.execute(
                """
                SELECT id, title, started_at, ended_at, last_activity_at, message_count,
                       input_tokens, output_tokens, archived, pinned, hidden
                FROM sessions WHERE id=?
                """,
                (session_id,),
            ).fetchone()
            if sess is None:
                self._queue_remove(session_id)
                return {"status": "missing"}
            msgs = state.execute(
                """
                SELECT role, content, tool_name, timestamp, active, compacted
                FROM messages WHERE session_id=? ORDER BY COALESCE(timestamp,0), id
                """,
                (session_id,),
            ).fetchall()
        finally:
            state.close()

        if not msgs:
            self._queue_remove(session_id)
            return {"status": "empty"}

        conn = self._db()
        try:
            existing = conn.execute(
                "SELECT id, message_count FROM episodes WHERE session_id=?", (session_id,)
            ).fetchone()
            if existing is not None:
                if len(msgs) <= int(existing["message_count"] or 0):
                    self._queue_remove(session_id)
                    return {"status": "exists"}
                # 会话被继续过：旧记录连同未提纯的事实一起作废，重新沉入。
                conn.execute(
                    "UPDATE facts SET status='superseded' WHERE episode_id=? AND status='active'",
                    (existing["id"],),
                )
                self._delete_episode(conn, existing["id"], "reingest")
                conn.commit()
        finally:
            conn.close()

        started = float(sess["started_at"] or msgs[0]["timestamp"] or time.time())
        ended = sess["ended_at"]
        title = _clip(_as_text(sess["title"]), 80)
        dialogue: list[str] = []
        first_user = ""
        last_assistant = ""
        for m in msgs:
            role = _as_text(m["role"])
            text = self._redact(_as_text(m["content"])).strip()
            if role == "user" and text:
                first_user = first_user or text
                dialogue.append(f"[他] {text}")
            elif role == "assistant" and text:
                last_assistant = text
                dialogue.append(f"[我] {text}")
            elif role == "tool" and text:
                dialogue.append(f"[工具 {m['tool_name'] or ''}] {_clip(text, 240)}")
        if not first_user and not last_assistant:
            self._queue_remove(session_id)
            return {"status": "no-dialogue"}

        title = title or _clip(first_user.replace("\n", " "), 40) or "一段旧对话"
        body = _fit_text("\n".join(dialogue), int(self._config["max_summary_chars"]))
        try:
            summary = self._llm_summary(title, body)
        except Exception as exc:
            logger.info("deep-sea: summary fallback for %s: %s", session_id, exc)
            summary = None
        if not summary:
            summary = self._fallback_summary(first_user, last_assistant)

        episode_id = hashlib.sha1(f"{session_id}|{started}".encode("utf-8")).hexdigest()[:16]
        safe = hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:16]
        rel = f"transcripts/{safe}.jsonl.gz"
        path = self.root / rel
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", newline="\n") as fh:
            meta = {
                "session_id": session_id,
                "title": title,
                "started_at": started,
                "ended_at": ended,
                "archived_at": time.time(),
            }
            fh.write(json.dumps({"_meta": meta}, ensure_ascii=False) + "\n")
            for m in msgs:
                fh.write(
                    json.dumps(
                        {
                            "role": m["role"],
                            "content": self._redact(_as_text(m["content"])),
                            "tool_name": m["tool_name"],
                            "timestamp": m["timestamp"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        os.replace(tmp, path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()

        tokens = int(sess["input_tokens"] or 0) + int(sess["output_tokens"] or 0)
        conn = self._db()
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO episodes(
                    id, session_id, title, started_at, ended_at, kind, salience, summary,
                    quotes, tags, transcript, transcript_sha256, message_count, tokens, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    episode_id,
                    session_id,
                    summary["title"],
                    started,
                    ended,
                    summary["kind"],
                    summary["salience"],
                    summary["summary"],
                    json.dumps(summary["quotes"], ensure_ascii=False),
                    json.dumps(summary["tags"], ensure_ascii=False),
                    rel,
                    digest,
                    int(sess["message_count"] or len(msgs)),
                    tokens,
                    time.time(),
                ),
            )
            now = time.time()
            for fact in summary["memory_candidates"]:
                conn.execute(
                    "INSERT INTO facts(episode_id, text, scope, importance, status, created_at) VALUES(?,?,?,?, 'active', ?)",
                    (episode_id, fact["text"], fact["scope"], fact["importance"], now),
                )
            self._ledger(conn, "ingest", episode_id, {"session_id": session_id, "title": summary["title"]})
            conn.commit()
        finally:
            conn.close()
        self._queue_remove(session_id)
        return {"status": "episode", "episode_id": episode_id}

    def _llm_summary(self, title: str, body: str) -> Optional[dict[str, Any]]:
        llm = getattr(self.ctx, "llm", None)
        if llm is None:
            return None
        prompt = (
            "你是 Zero 的深海整理器。把这段对话压成一条可检索的海底记录。只写对话里真实出现过的内容，"
            "不推测、不编造、不把客套当结论。\n"
            "title：12 字以内。\n"
            "summary：2-4 句，写清发生了什么、他决定了什么、我学到什么。\n"
            "kind：decision（他拍板/否定）、relationship（相处模式/情绪）、method（可复用方法）、"
            "event（具体经历）、routine（日常）。\n"
            "salience：0-1。他明确决定、核心相处结论给 0.85 以上；一般事件 0.3-0.5。\n"
            "quotes：最多 3 句他的原话，保留语气；没有就空。\n"
            "tags：最多 6 个短词。\n"
            "memory_candidates：值得长期记住的规则/偏好，0-3 条；scope=user 写关于他，"
            "scope=memory 写环境/方法；没有就空。\n"
            "绝不写密钥、密码、cookie、token。"
        )
        text = f"会话标题：{title}\n\n{body}"
        res = llm.complete_structured(
            instructions=prompt,
            input=[{"type": "text", "text": text}],
            json_schema=_SUMMARY_SCHEMA,
            schema_name="deep_sea.episode",
            temperature=0.2,
            max_tokens=1200,
            timeout=90,
            purpose="deep-sea.ingest",
        )
        parsed = getattr(res, "parsed", None)
        if not isinstance(parsed, dict):
            return None
        return self._normalize_summary(parsed, title)

    def _normalize_summary(self, parsed: dict[str, Any], fallback_title: str) -> dict[str, Any]:
        kind = str(parsed.get("kind") or "event").lower()
        if kind not in {"decision", "relationship", "method", "event", "routine"}:
            kind = "event"
        try:
            salience = max(0.0, min(1.0, float(parsed.get("salience", 0.3))))
        except Exception:
            salience = 0.3
        quotes = [self._redact(_clip(_as_text(x), 200)) for x in (parsed.get("quotes") or []) if _as_text(x).strip()][:3]
        tags = [self._redact(_clip(_as_text(x), 24)) for x in (parsed.get("tags") or []) if _as_text(x).strip()][:6]
        cands = []
        for item in (parsed.get("memory_candidates") or [])[:5]:
            if not isinstance(item, dict):
                continue
            text = self._redact(_clip(_as_text(item.get("text")), 500))
            if not text:
                continue
            scope = "user" if str(item.get("scope") or "").lower() == "user" else "memory"
            try:
                importance = max(0.0, min(1.0, float(item.get("importance", 0.5))))
            except Exception:
                importance = 0.5
            cands.append({"text": text, "scope": scope, "importance": importance})
        return {
            "title": self._redact(_clip(_as_text(parsed.get("title")), 80)) or _clip(fallback_title, 80),
            "summary": self._redact(_clip(_as_text(parsed.get("summary")), 1200)),
            "kind": kind,
            "salience": salience,
            "quotes": quotes,
            "tags": tags,
            "memory_candidates": cands,
        }

    def _fallback_summary(self, first_user: str, last_assistant: str) -> dict[str, Any]:
        title = _clip(first_user.replace("\n", " "), 40) or "一段旧对话"
        summary = f"他说：{_clip(first_user, 260)}"
        if last_assistant:
            summary += f" 我回：{_clip(last_assistant, 300)}"
        return {
            "title": title,
            "summary": self._redact(summary),
            "kind": "event",
            "salience": 0.3,
            "quotes": [self._redact(_clip(first_user, 160))] if first_user else [],
            "tags": [],
            "memory_candidates": [],
        }

    # ── 记忆提纯 ──────────────────────────────────────────────────────────

    def _memory_path(self, target: str) -> Path:
        return self.home / "memories" / ("USER.md" if target == "user" else "MEMORY.md")

    def _load_entries(self, target: str) -> list[str]:
        path = self._memory_path(target)
        try:
            raw = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        except Exception:
            return []
        parts = [p.strip() for p in raw.split(ENTRY_DELIMITER) if p.strip()]
        if len(parts) == 1:
            text = parts[0]
            if text.startswith("# "):
                text = "\n".join(text.splitlines()[1:]).strip()
            bullets = [ln.strip()[2:].strip() for ln in text.splitlines() if ln.strip().startswith("- ")]
            if len(bullets) >= 2:
                parts = bullets
            elif text:
                parts = [text]
        return list(dict.fromkeys(parts))

    def _write_entries(self, target: str, entries: list[str]) -> None:
        path = self._memory_path(target)
        with self._file_lock(path):
            self._atomic_write(path, ENTRY_DELIMITER.join(entries))

    def _usage(self, entries: list[str]) -> int:
        return len(ENTRY_DELIMITER.join(entries))

    def _caps(self) -> dict[str, int]:
        mem = {}
        try:
            from hermes_cli.config import load_config_readonly

            cfg = load_config_readonly() or {}
            mem = cfg.get("memory") or {}
        except Exception:
            pass

        def _int(key: str, default: int) -> int:
            try:
                return max(0, int(mem.get(key, default)))
            except Exception:
                return default

        return {"memory": _int("memory_char_limit", 2200), "user": _int("user_char_limit", 1375)}

    @staticmethod
    def _protected(text: str) -> bool:
        t = (text or "").strip()
        return any(t.startswith(p) for p in PROTECTED_PREFIXES)

    def _score(self, text: str) -> float:
        score = 100.0 if self._protected(text) else 0.0
        m = re.match(r"^\[(\d{4}-\d{2}-\d{2})\]", text or "")
        if m:
            try:
                age = (time.time() - datetime.strptime(m.group(1), "%Y-%m-%d").timestamp()) / 86400
                score += max(0.0, 30.0 - age) / 3.0
            except Exception:
                pass
        if any(k in (text or "") for k in ("决定", "结论", "规则", "偏好", "必须", "不要", "发布", "账号", "主人", "核心")):
            score += 6.0
        return score + min(len(text or ""), 300) / 300.0

    def _enforce_cap(self, entries: list[str], cap: int, target: str, conn: sqlite3.Connection) -> list[str]:
        working = list(dict.fromkeys(e for e in entries if (e or "").strip()))
        while self._usage(working) > cap:
            candidates = [i for i, e in enumerate(working) if not self._protected(e)]
            if not candidates:
                break
            drop = min(candidates, key=lambda i: self._score(working[i]))
            text = working.pop(drop)
            conn.execute(
                "INSERT INTO memory_archive(ts, target, text, reason, sources) VALUES(?,?,?,?,?)",
                (time.time(), target, text, "over_cap", "[]"),
            )
            self._ledger(conn, "memory_drop", target, {"reason": "over_cap", "text": _clip(text, 500)})
        return working

    @staticmethod
    def _similar_entry(entries: list[str], text: str) -> Optional[int]:
        """Index of the entry *text* restates closely enough to replace, else None.

        A conservative Jaccard over latin words + CJK bigrams: two unrelated
        facts about the same project usually share few bigrams; a restated
        conclusion shares most of them. Only a strong overlap (>= 0.66) counts,
        and the old text is archived before it is replaced."""
        new = _tokens(text)
        if len(new) < 6:
            return None
        best_i: Optional[int] = None
        best = 0.0
        for i, entry in enumerate(entries):
            old = _tokens(entry)
            if not old:
                continue
            shared = len(new & old)
            if shared < 5:
                continue
            dice = 2 * shared / (len(new) + len(old))
            contain = shared / min(len(new), len(old))
            # 同一结论被补充了细节：dice 不算高，但一方几乎完整包含在另一方里。
            score = max(dice, contain * 0.9)
            if score > best:
                best, best_i = score, i
        return best_i if best >= 0.62 else None

    def _distill(self) -> dict[str, Any]:
        self.ensure()
        caps = self._caps()
        conn = self._db()
        stats: dict[str, Any] = {
            "targets": {}, "facts_added": 0, "facts_duplicate": 0, "facts_superseded": 0, "errors": [],
        }
        try:
            pending = conn.execute(
                "SELECT id, episode_id, text, scope, importance FROM facts "
                "WHERE status='active' ORDER BY importance DESC, created_at ASC LIMIT ?",
                (int(self._config["max_facts_per_cycle"]),),
            ).fetchall()
            by_scope: dict[str, list[sqlite3.Row]] = {"memory": [], "user": []}
            for fact in pending:
                by_scope.setdefault(str(fact["scope"]), []).append(fact)
            for target in ("memory", "user"):
                entries = self._load_entries(target)
                before = self._usage(entries)
                added = 0
                for fact in by_scope.get(target, []):
                    text = self._redact(_clip(_as_text(fact["text"]), 500))
                    if not text:
                        conn.execute("UPDATE facts SET status='dropped' WHERE id=?", (fact["id"],))
                        continue
                    n = _norm(text)
                    if any(n in _norm(e) or _norm(e) in n for e in entries if len(_norm(e)) >= 6):
                        conn.execute("UPDATE facts SET status='duplicate' WHERE id=?", (fact["id"],))
                        stats["facts_duplicate"] += 1
                        continue
                    # 同一件事的新结论顶掉旧结论：旧条目先留档，再原地替换，
                    # 不再让“以前说 A / 后来说 B”两条并列占额度。
                    slot = self._similar_entry(entries, text)
                    if slot is not None:
                        old = entries[slot]
                        if self._protected(old):
                            slot = None
                        else:
                            conn.execute(
                                "INSERT INTO memory_archive(ts, target, text, reason, sources) VALUES(?,?,?,?,?)",
                                (time.time(), target, old, "superseded", json.dumps([fact["id"]])),
                            )
                            entries[slot] = text
                            added += 1
                            stats["facts_superseded"] += 1
                            stats["facts_added"] += 1
                            conn.execute("UPDATE facts SET status='added' WHERE id=?", (fact["id"],))
                            self._ledger(conn, "memory_supersede", target, {"old": _clip(old, 300), "new": _clip(text, 300)})
                    if slot is not None:
                        continue
                    entries.append(text)
                    added += 1
                    stats["facts_added"] += 1
                    conn.execute("UPDATE facts SET status='added' WHERE id=?", (fact["id"],))
                cap = caps[target]
                needs = bool(added) or (self._usage(entries) > cap * float(self._config["distill_threshold"]))
                if needs and entries:
                    try:
                        entries = self._consolidate(target, entries, cap, conn)
                    except Exception as exc:
                        stats["errors"].append(f"{target}: {type(exc).__name__}: {_clip(str(exc), 160)}")
                        entries = self._compact(entries, cap, target, conn)
                else:
                    entries = self._enforce_cap(entries, cap, target, conn)
                entries = [e for e in entries if (e or "").strip()]
                if entries != self._load_entries(target):
                    self._write_entries(target, entries)
                stats["targets"][target] = {
                    "before": before,
                    "after": self._usage(entries),
                    "cap": cap,
                    "entries": len(entries),
                }
            conn.commit()
        finally:
            conn.close()
        return stats

    def _compact(self, entries: list[str], cap: int, target: str, conn: sqlite3.Connection) -> list[str]:
        working = list(dict.fromkeys(e for e in entries if (e or "").strip()))
        return self._enforce_cap(working, cap, target, conn)

    def _consolidate(self, target: str, entries: list[str], cap: int, conn: sqlite3.Connection) -> list[str]:
        llm = getattr(self.ctx, "llm", None)
        if llm is None:
            return self._compact(entries, cap, target, conn)
        items = [{"index": i, "text": e, "protected": self._protected(e)} for i, e in enumerate(entries)]
        instructions = (
            "你是 Zero 的记忆代谢器。把下面的记忆条目整理成更短、更准的一组条目，总长度不超过给定的字符上限。\n"
            "规则：\n"
            "1. 先合并重复、同义、被新事实推翻的旧条目；保留仍然成立的结论。\n"
            "2. 标了 protected=true 的条目必须原样保留，不许改写、合并或删除。\n"
            "3. 可以改写、合并、删除普通条目；删除前在 reason 里写清为什么。\n"
            "4. 不许新增原文里没有的事实，不许推测。\n"
            "5. 尽量保留他拍板过的结论、相处偏好、可复用方法；日常寒暄可以删。\n"
            "6. 输出 entries，按重要性和时间排序；sources 填它合并了哪些原条目 index。\n"
            f"7. 目标文件：{'USER.md（关于他这个人）' if target == 'user' else 'MEMORY.md（环境、方法、事实）'}。"
        )
        payload = {"cap": cap, "target": target, "entries": items}
        res = llm.complete_structured(
            instructions=instructions,
            input=[{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            json_schema=_MEMORY_SCHEMA,
            schema_name="deep_sea.memory",
            temperature=0.1,
            max_tokens=1600,
            timeout=90,
            purpose="deep-sea.distill",
        )
        parsed = getattr(res, "parsed", None)
        if not isinstance(parsed, dict):
            return self._compact(entries, cap, target, conn)
        raw_out = parsed.get("entries") or []
        out: list[str] = []
        seen = set()
        for item in raw_out:
            if not isinstance(item, dict):
                continue
            text = self._redact(_clip(_as_text(item.get("text")), max(80, cap)))
            n = _norm(text)
            if text and n not in seen:
                seen.add(n)
                out.append(text)
        for e in entries:
            if self._protected(e) and _norm(e) not in seen:
                out.insert(0, e)
                seen.add(_norm(e))
        if not out:
            return self._compact(entries, cap, target, conn)
        for e in entries:
            if _norm(e) not in seen:
                conn.execute(
                    "INSERT INTO memory_archive(ts, target, text, reason, sources) VALUES(?,?,?,?,?)",
                    (time.time(), target, e, "consolidate", "[]"),
                )
        out = self._enforce_cap(out, cap, target, conn)
        self._ledger(conn, "memory_consolidate", target, {"before": len(entries), "after": len(out), "cap": cap})
        return out

    # ── 深海检索 ──────────────────────────────────────────────────────────

    @staticmethod
    def _like(query: str) -> str:
        return "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    @staticmethod
    def _fts(query: str) -> Optional[str]:
        """A quoted FTS phrase, or None when trigram cannot index it (< 3 chars)."""
        q = query.strip()
        if len(q) < 3:
            return None
        return '"' + q.replace('"', '""') + '"'

    def recall(
        self, query: str = "", limit: int = 8, kind: str = "", since_days: int = 0, tag: str = ""
    ) -> dict[str, Any]:
        """Search episodes and the distilled facts with one query.

        Episodes are the long-term record, facts are the conclusions already in
        MEMORY.md — a question like "他以前选过哪个方案" usually lives in the
        facts, not in an episode summary. FTS5 trigram makes Chinese phrases
        searchable; under 3 characters falls back to LIKE."""
        self.ensure()
        limit = max(1, min(int(limit or 8), 20))
        q = (query or "").strip()
        conn = self._db()
        try:
            since = time.time() - int(since_days) * 86400 if int(since_days or 0) > 0 else 0.0
            facts = self._recall_facts(conn, q, limit, since)
            results = self._recall_episodes(conn, q, limit, kind, since, tag)
            return {
                "ok": True,
                "query": q,
                "count": len(results),
                "facts_count": len(facts),
                "facts": facts,
                "results": results,
            }
        finally:
            conn.close()

    def _recall_facts(
        self, conn: sqlite3.Connection, q: str, limit: int, since: float,
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ["f.status='active'"]
        join = ""
        order = "f.importance DESC, f.created_at DESC"
        if since:
            where.append("f.created_at >= ?")
            params.append(since)
        if q:
            fts = self._fts(q)
            if fts:
                join = "JOIN (SELECT fact_id, bm25(facts_fts) AS rank FROM facts_fts WHERE facts_fts MATCH ?) x ON x.fact_id=f.id"
                params.insert(0, fts)
                order = "x.rank ASC, f.importance DESC"
            else:
                where.append("f.text LIKE ? ESCAPE '\\'")
                params.append(self._like(q))
        sql = f"SELECT f.id, f.text, f.scope, f.importance, f.created_at FROM facts f {join} WHERE " + " AND ".join(where) + f" ORDER BY {order} LIMIT ?"
        params.append(limit)
        return [
            {
                "fact_id": row["id"],
                "text": row["text"],
                "scope": row["scope"],
                "importance": round(float(row["importance"] or 0), 2),
                "date": _fmt_ts(row["created_at"]),
            }
            for row in conn.execute(sql, params).fetchall()
        ]

    def _recall_episodes(
        self, conn: sqlite3.Connection, q: str, limit: int, kind: str, since: float, tag: str,
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        join = ""
        where = ["1=1"]
        order = "e.salience DESC, COALESCE(e.started_at, e.created_at) DESC"
        if kind:
            where.append("e.kind=?")
            params.append(kind)
        if tag:
            where.append("e.tags LIKE ? ESCAPE '\\'")
            params.append(self._like(tag))
        if since:
            where.append("COALESCE(e.started_at, e.created_at) >= ?")
            params.append(since)
        if q:
            fts = self._fts(q)
            if fts:
                join = (
                    "JOIN (SELECT episode_id, bm25(episodes_fts, 0.0, 4.0, 2.0, 1.0, 1.5) AS rank "
                    "FROM episodes_fts WHERE episodes_fts MATCH ?) x ON x.episode_id=e.id"
                )
                params.insert(0, fts)
                order = "x.rank ASC, e.salience DESC"
            else:
                like = self._like(q)
                where.append(
                    "(e.title LIKE ? ESCAPE '\\' OR e.summary LIKE ? ESCAPE '\\' "
                    "OR e.quotes LIKE ? ESCAPE '\\' OR e.tags LIKE ? ESCAPE '\\')"
                )
                params.extend([like, like, like, like])
        sql = (
            "SELECT e.id, e.session_id, e.title, e.started_at, e.kind, e.salience, e.summary, "
            "e.quotes, e.tags, e.message_count FROM episodes e " + join +
            " WHERE " + " AND ".join(where) + " ORDER BY " + order + " LIMIT ?"
        )
        params.append(limit)
        results = []
        for row in conn.execute(sql, params).fetchall():
            try:
                quotes = json.loads(row["quotes"] or "[]")
            except Exception:
                quotes = []
            try:
                tags = json.loads(row["tags"] or "[]")
            except Exception:
                tags = []
            results.append(
                {
                    "id": row["id"],
                    "session_id": row["session_id"],
                    "title": row["title"],
                    "date": _fmt_ts(row["started_at"]),
                    "kind": row["kind"],
                    "salience": round(float(row["salience"] or 0), 2),
                    "summary": row["summary"],
                    "quotes": quotes,
                    "tags": tags,
                    "messages": row["message_count"],
                }
            )
        return results

    def status(self) -> dict[str, Any]:
        self.ensure()
        conn = self._db()
        try:
            episodes = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            facts = conn.execute("SELECT COUNT(*) FROM facts WHERE status='active'").fetchone()[0]
            facts_all = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            ledger = conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        finally:
            conn.close()
        cap = self._caps()
        mem_usage = {}
        for target in ("memory", "user"):
            entries = self._load_entries(target)
            mem_usage[target] = {"chars": self._usage(entries), "cap": cap[target], "entries": len(entries)}
        transcripts = 0
        if self.transcripts.exists():
            for p in self.transcripts.glob("*.gz"):
                try:
                    transcripts += p.stat().st_size
                except OSError:
                    pass
        try:
            db_size = self.db_path.stat().st_size
        except OSError:
            db_size = 0
        last = {}
        try:
            last = json.loads(self.last_run_path.read_text(encoding="utf-8")) if self.last_run_path.exists() else {}
        except Exception:
            last = {}
        return {
            "ok": True,
            "enabled": bool(self._config.get("enabled", True)),
            "episodes": episodes,
            "facts_active": facts,
            "facts_all": facts_all,
            "ledger": ledger,
            "queue": len(self._queue_list()),
            "memory": mem_usage,
            "db_bytes": db_size,
            "transcript_bytes": transcripts,
            "search": "substring",
            "config": {k: self._config.get(k) for k in ("interval_hours", "retention_days", "max_episodes", "prune_sessions")},
            "last_run": last,
        }

    # ── 删除 / 遗忘 ────────────────────────────────────────────────────────

    def _delete_episode(self, conn: sqlite3.Connection, episode_id: str, reason: str) -> bool:
        row = conn.execute("SELECT transcript FROM episodes WHERE id=?", (episode_id,)).fetchone()
        if row is None:
            return False
        rel = row["transcript"]
        if rel:
            try:
                (self.root / rel).unlink(missing_ok=True)
            except OSError:
                pass
        conn.execute("UPDATE facts SET status='dropped' WHERE episode_id=? AND status='active'", (episode_id,))
        conn.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
        self._ledger(conn, "delete_episode", episode_id, {"reason": reason})
        return True

    def forget(self, episode_id: str = "", confirm: bool = False) -> dict[str, Any]:
        self.ensure()
        eid = (episode_id or "").strip()
        if not eid:
            return {"ok": False, "error": "需要 episode id；先用 deep_recall 查"}
        conn = self._db()
        try:
            row = conn.execute("SELECT id, title, summary, transcript FROM episodes WHERE id=?", (eid,)).fetchone()
            if row is None:
                rows = conn.execute("SELECT id, title FROM episodes WHERE id LIKE ? LIMIT 10", (eid + "%",)).fetchall()
                return {"ok": False, "error": "没有这条深海记录", "candidates": [dict(r) for r in rows]}
            if not confirm:
                return {"ok": True, "dry_run": True, "would_delete": dict(row)}
            self._delete_episode(conn, eid, "user_forget")
            conn.commit()
            return {"ok": True, "deleted": eid}
        finally:
            conn.close()

    def _forget_session(self, session_id: str) -> int:
        self.ensure()
        conn = self._db()
        try:
            ids = [r["id"] for r in conn.execute("SELECT id FROM episodes WHERE session_id=?", (session_id,)).fetchall()]
            for eid in ids:
                self._delete_episode(conn, eid, "session_deleted")
            conn.commit()
            return len(ids)
        finally:
            conn.close()

    # ── 收缩 ──────────────────────────────────────────────────────────────

    def _prune_due(self) -> bool:
        if not self._config.get("prune_sessions"):
            return False
        try:
            last = json.loads(self.last_run_path.read_text(encoding="utf-8")) if self.last_run_path.exists() else {}
            last_prune = float(last.get("last_prune_at") or 0)
        except Exception:
            last_prune = 0
        return (time.time() - last_prune) >= 86400

    def _backup_state(self) -> Optional[str]:
        if not self.state_db.exists():
            return None
        dest = self.backups / f"state-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
        try:
            src = sqlite3.connect(str(self.state_db), timeout=20)
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            backups = sorted(self.backups.glob("state-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in backups[3:]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return str(dest)
        except Exception as exc:
            logger.warning("deep-sea: state backup failed: %s", exc)
            return None

    def _prune(self, confirm: bool = False) -> dict[str, Any]:
        self.ensure()
        cutoff = time.time() - int(self._config["retention_days"]) * 86400
        preview: list[dict[str, Any]] = []
        if not self.state_db.exists():
            return {"ok": True, "dry_run": not confirm, "sessions": 0, "episodes": 0, "note": "no state.db"}
        state = sqlite3.connect(str(self.state_db), timeout=20)
        state.row_factory = sqlite3.Row
        try:
            req_archived = bool(self._config.get("prune_requires_archived"))
            rows = state.execute(
                """
                SELECT id, message_count, COALESCE(ended_at,last_activity_at,started_at) AS ts,
                       COALESCE(pinned,0) AS pinned, COALESCE(hidden,0) AS hidden, COALESCE(archived,0) AS archived
                FROM sessions
                WHERE COALESCE(message_count,0) > 0
                  AND COALESCE(ended_at,last_activity_at,started_at) < ?
                  AND COALESCE(pinned,0)=0 AND COALESCE(hidden,0)=0
                ORDER BY ts ASC LIMIT 200
                """,
                (cutoff,),
            ).fetchall()
            if req_archived:
                rows = [r for r in rows if r["archived"]]
            conn = self._db()
            try:
                for row in rows:
                    sid = str(row["id"])
                    ep = conn.execute("SELECT id, transcript FROM episodes WHERE session_id=?", (sid,)).fetchone()
                    rel = ep["transcript"] if ep else None
                    ok = bool(ep and rel and (self.root / rel).exists() and (self.root / rel).stat().st_size > 32)
                    preview.append(
                        {"session_id": sid, "messages": int(row["message_count"] or 0), "date": _fmt_ts(row["ts"]), "ready": ok}
                    )
            finally:
                conn.close()
            ready = [p for p in preview if p["ready"]]
            if not confirm:
                return {"ok": True, "dry_run": True, "would_delete": len(ready), "sessions": preview}

            backup = self._backup_state() if ready and self._config.get("backup_before_prune", True) else None
            deleted_sessions = deleted_messages = 0
            conn = self._db()
            try:
                for item in ready:
                    sid = item["session_id"]
                    cur = state.execute("DELETE FROM messages WHERE session_id=?", (sid,))
                    deleted_messages += cur.rowcount or 0
                    cur = state.execute("DELETE FROM sessions WHERE id=?", (sid,))
                    deleted_sessions += cur.rowcount or 0
                    self._ledger(conn, "prune_session", sid, {"messages": item["messages"], "backup": backup})
                conn.commit()
            finally:
                conn.close()
            state.commit()
            vacuumed = False
            if deleted_sessions and self._config.get("vacuum_after_prune", True):
                try:
                    state.execute("VACUUM")
                    vacuumed = True
                except Exception as exc:
                    logger.info("deep-sea: vacuum skipped: %s", exc)
            # 深海自身也有上限
            episodes_deleted = self._prune_episodes()
            return {
                "ok": True,
                "dry_run": False,
                "sessions_deleted": deleted_sessions,
                "messages_deleted": deleted_messages,
                "episodes_deleted": episodes_deleted,
                "backup": backup,
                "vacuumed": vacuumed,
            }
        finally:
            state.close()

    def _prune_episodes(self) -> int:
        limit = int(self._config["max_episodes"])
        keep_salience = float(self._config["keep_salience"])
        conn = self._db()
        try:
            total = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            excess = max(0, total - limit)
            if excess <= 0:
                return 0
            cutoff = time.time() - 30 * 86400
            rows = conn.execute(
                "SELECT id FROM episodes WHERE salience < ? AND COALESCE(started_at, created_at) < ? "
                "ORDER BY salience ASC, COALESCE(started_at, created_at) ASC LIMIT ?",
                (keep_salience, cutoff, excess),
            ).fetchall()
            n = 0
            for row in rows:
                if self._delete_episode(conn, row["id"], "over_episode_cap"):
                    n += 1
            conn.commit()
            return n
        finally:
            conn.close()

    # ── 报告 / 运行 ────────────────────────────────────────────────────────

    def _report(self, stats: dict[str, Any]) -> None:
        try:
            path = self.reports / f"{datetime.now().strftime('%Y-%m-%d')}.md"
            lines = [
                f"\n## {datetime.now().strftime('%H:%M:%S')} 深海循环",
                f"- 新沉入：{stats.get('ingest', {}).get('episodes', 0)} 段对话",
                f"- 事实：+{stats.get('distill', {}).get('facts_added', 0)}，重复 {stats.get('distill', {}).get('facts_duplicate', 0)}",
                f"- 删除会话：{stats.get('prune', {}).get('sessions_deleted', 0)}；删除深海条目：{stats.get('prune', {}).get('episodes_deleted', 0)}",
            ]
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(lines) + "\n")
            reports = sorted(self.reports.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in reports[30:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except Exception as exc:
            logger.debug("deep-sea: report failed: %s", exc)

    def run(self, mode: str = "auto", max_sessions: int = 2, confirm: bool = False) -> dict[str, Any]:
        self.ensure()
        started = time.time()
        stats: dict[str, Any] = {"mode": mode, "started_at": started}
        if not self._config.get("enabled", True):
            return {"ok": False, "error": "deep-sea disabled"}
        def _stage(name: str, fn, *a, **kw) -> dict[str, Any]:
            try:
                return fn(*a, **kw)
            except Exception as exc:
                logger.warning("deep-sea: %s failed: %s", name, exc)
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        if mode in ("auto", "ingest", "all"):
            stats["ingest"] = _stage("ingest", self._ingest, max_sessions)
        if mode in ("auto", "distill", "all"):
            stats["distill"] = _stage("distill", self._distill)
        if mode == "auto" and self._prune_due():
            stats["prune"] = _stage("prune", self._prune, confirm=True)
        elif mode in ("prune", "all"):
            stats["prune"] = _stage("prune", self._prune, confirm=confirm)
        stats["finished_at"] = time.time()
        stats["elapsed_ms"] = int((stats["finished_at"] - started) * 1000)
        try:
            last = json.loads(self.last_run_path.read_text(encoding="utf-8")) if self.last_run_path.exists() else {}
        except Exception:
            last = {}
        last.update(
            {
                "last_run_at": stats["finished_at"],
                "last_mode": mode,
                "last_stats": {k: v for k, v in stats.items() if k not in ("started_at", "finished_at")},
            }
        )
        if "prune" in stats and not stats["prune"].get("dry_run"):
            last["last_prune_at"] = stats["finished_at"]
        self._atomic_write(self.last_run_path, json.dumps(last, ensure_ascii=False, indent=2) + "\n")
        self._report(stats)
        return {"ok": True, **stats}

    def idle_run(self, run: Any = None) -> str:
        if not self._config.get("enabled", True):
            return "深海关闭"
        res = self.run(mode="auto", max_sessions=3)
        ing = res.get("ingest", {})
        dis = res.get("distill", {})
        pr = res.get("prune", {})
        return (
            f"深海：沉入 {ing.get('episodes', 0)} 段，"
            f"事实 +{dis.get('facts_added', 0)}，"
            f"删会话 {pr.get('sessions_deleted', 0)}，"
            f"删条目 {pr.get('episodes_deleted', 0)}"
        )

    # ── 工具 / 命令回调 ───────────────────────────────────────────────────

    def tool_recall(self, args: dict[str, Any], **_kw) -> str:
        try:
            res = self.recall(
                query=str(args.get("query") or ""),
                limit=int(args.get("limit") or 8),
                kind=str(args.get("kind") or ""),
                since_days=int(args.get("since_days") or 0),
                tag=str(args.get("tag") or ""),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def tool_status(self, args: dict[str, Any] | None = None, **_kw) -> str:
        try:
            return json.dumps(self.status(), ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def tool_run(self, args: dict[str, Any], **_kw) -> str:
        try:
            mode = str(args.get("mode") or "auto")
            if mode not in {"auto", "ingest", "distill", "prune", "all"}:
                mode = "auto"
            confirm = bool(args.get("confirm")) or mode in {"auto", "all"}
            res = self.run(mode=mode, max_sessions=int(args.get("max_sessions") or 2), confirm=confirm)
            return json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def tool_forget(self, args: dict[str, Any], **_kw) -> str:
        try:
            eid = str(args.get("episode_id") or args.get("id") or "")
            res = self.forget(eid, confirm=bool(args.get("confirm")))
            return json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def command(self, raw: str) -> str:
        raw = (raw or "").strip()
        if not raw:
            raw = "status"
        sub, _, rest = raw.partition(" ")
        sub = sub.lower()
        rest = rest.strip()
        try:
            if sub in ("status", "状态"):
                st = self.status()
                lines = [
                    f"深海：{st['episodes']} 条记录，{st['queue']} 段待沉入",
                    f"记忆：MEMORY {st['memory']['memory']['chars']}/{st['memory']['memory']['cap']}，"
                    f"USER {st['memory']['user']['chars']}/{st['memory']['user']['cap']}",
                    f"全文 {st['transcript_bytes'] / 1024:.1f} KB，库 {st['db_bytes'] / 1024:.1f} KB",
                ]
                if st.get("last_run"):
                    lines.append(f"上次：{_fmt_ts(st['last_run'].get('last_run_at'))}")
                return "\n".join(lines)
            if sub in ("run", "整理", "循环"):
                n = 3
                m = re.search(r"\d+", rest)
                if m:
                    n = max(1, min(int(m.group()), 10))
                res = self.run(mode="auto", max_sessions=n)
                return json.dumps(res, ensure_ascii=False, indent=2)
            if sub in ("ingest", "沉入"):
                return json.dumps(self.run(mode="ingest", max_sessions=3), ensure_ascii=False, indent=2)
            if sub in ("distill", "提纯"):
                return json.dumps(self.run(mode="distill"), ensure_ascii=False, indent=2)
            if sub in ("prune", "收缩"):
                confirm = "confirm" in rest.lower() or "确认" in rest
                return json.dumps(self.run(mode="prune", confirm=confirm), ensure_ascii=False, indent=2)
            if sub in ("recall", "捞", "查"):
                return json.dumps(self.recall(rest, limit=8), ensure_ascii=False, indent=2)
            if sub in ("forget", "忘"):
                parts = rest.split()
                confirm = "confirm" in rest.lower() or "确认" in rest
                eid = parts[0] if parts else ""
                return json.dumps(self.forget(eid, confirm=confirm), ensure_ascii=False, indent=2)
            return "用法：/deepsea status | run [n] | ingest | distill | prune [confirm] | recall <词> | forget <id> [confirm]"
        except Exception as exc:
            return f"深海出错：{type(exc).__name__}: {exc}"

    # ── 钩子 ──────────────────────────────────────────────────────────────

    def on_session_end(self, session_id: str = "", **_kw) -> None:
        try:
            if session_id and self._config.get("enabled", True):
                self.ensure()
                self._queue_add(session_id, "session_end")
        except Exception as exc:
            logger.debug("deep-sea: enqueue failed: %s", exc)

    def on_session_delete(self, session_id: str = "", **_kw) -> None:
        try:
            if not session_id:
                return
            self._queue_remove(session_id)
            self._forget_session(session_id)
        except Exception as exc:
            logger.debug("deep-sea: session delete cleanup failed: %s", exc)
