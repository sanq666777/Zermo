"""Zero 例子库引擎。

教东西靠真实案例和理由，不靠堆规矩：
- 一张卡片 = 场景 / 问题 / 反例 / 正例 / 为什么 / 来源；
- 检索只看意思和领域，命中后把 2-3 张卡连同理由交给模型；
- 用过就记一次，帮上忙权重升，帮倒忙权重降；长期不用按半衰期变轻；
- 太轻的卡退休但保留，不删，哪天又被证明有用还能捞回来。

三个入口：工具 example_add、inbox/*.jsonl 丢文件、会话结束后的自动整理（后续）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "decay_days": 90.0,
    "retire_below": 0.12,
    "recall_limit": 3,
    "inject_limit": 2,
    "inject_keywords": ["例子", "案例", "类似的", "以前怎么", "当时怎么", "有没有类似"],
    "inject_max_chars": 1400,
    "inject_min_chars": 8,
}

_FIELDS = ("scene", "problem", "anti", "example", "why", "source", "domain")


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _clip(text: str, limit: int) -> str:
    text = _as_text(text)
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _fmt_ts(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")
    except Exception:
        return "-"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _day_span(ts: Optional[float]) -> float:
    if not ts:
        return 0.0
    return max(0.0, (time.time() - float(ts)) / 86400.0)


def _match_query(query: str) -> Optional[str]:
    """FTS5 查询串：整句 + 中文三字片段 + 英文词，用 OR 连起来。

    trigram 索引只认 3 字以上的片段；整句常常一个字不差地命中不了，
    所以拆成片段 OR，命中片段多的文档 bm25 更靠前。"""
    q = (query or "").strip()
    if not q:
        return None
    terms: list[str] = []
    if len(q) >= 3:
        terms.append(q)
    for run in re.findall(r"[一-鿿]+", q):
        terms.extend(run[i:i + 3] for i in range(len(run) - 2))
    terms.extend(re.findall(r"[A-Za-z0-9_]{3,}", q))
    uniq = list(dict.fromkeys(t for t in terms if len(t) >= 3))[:32]
    if not uniq:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in uniq)


def _like(query: str) -> str:
    return "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _bigrams(query: str) -> list[str]:
    """两字片段，给 trigram 索引搜不到的短词兜底（“导演”“站位”）。"""
    terms: list[str] = []
    for run in re.findall(r"[一-鿿]+", query or ""):
        terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    terms.extend(w for w in re.findall(r"[A-Za-z0-9_]{2,}", query or "") if len(w) >= 2)
    return list(dict.fromkeys(t for t in terms if len(t) >= 2))[:16]


class ExampleLibrary:
    def __init__(self, ctx: Any, home: Optional[Path] = None) -> None:
        self.ctx = ctx
        self.home = Path(home or get_hermes_home())
        self.root = self.home / "example-library"
        self.db_path = self.root / "library.db"
        self.config_path = self.root / "config.json"
        self.inbox = self.root / "inbox"
        self.processed = self.inbox / "processed"
        self._lock = threading.Lock()
        self._ready = False
        self._config = self._load_config()

    # ── 基础 ──────────────────────────────────────────────────────────────

    def _load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULTS)
        try:
            if self.config_path.exists():
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except Exception as exc:
            logger.warning("example-library: bad config.json: %s", exc)
        return cfg

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def ensure(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            for d in (self.root, self.inbox, self.processed):
                d.mkdir(parents=True, exist_ok=True)
            self._config = self._load_config()
            if not self.config_path.exists():
                self.config_path.write_text(
                    json.dumps(self._config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            conn = self._db()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS examples (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ext_id TEXT UNIQUE,
                        domain TEXT NOT NULL DEFAULT '',
                        scene TEXT NOT NULL DEFAULT '',
                        problem TEXT NOT NULL DEFAULT '',
                        anti TEXT NOT NULL DEFAULT '',
                        example TEXT NOT NULL DEFAULT '',
                        why TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT '',
                        weight REAL NOT NULL DEFAULT 1.0,
                        uses INTEGER NOT NULL DEFAULT 0,
                        helped INTEGER NOT NULL DEFAULT 0,
                        hurt INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at REAL NOT NULL,
                        last_used REAL
                    );
                    CREATE INDEX IF NOT EXISTS idx_examples_domain ON examples(domain, status);
                    CREATE VIRTUAL TABLE IF NOT EXISTS examples_fts USING fts5(
                        example_id UNINDEXED, scene, problem, anti, example, why, domain,
                        tokenize='trigram'
                    );
                    CREATE TRIGGER IF NOT EXISTS examples_fts_ai AFTER INSERT ON examples BEGIN
                        INSERT INTO examples_fts(example_id, scene, problem, anti, example, why, domain)
                        VALUES (new.id, new.scene, new.problem, new.anti, new.example, new.why, new.domain);
                    END;
                    CREATE TRIGGER IF NOT EXISTS examples_fts_ad AFTER DELETE ON examples BEGIN
                        DELETE FROM examples_fts WHERE example_id = old.id;
                    END;
                    CREATE TRIGGER IF NOT EXISTS examples_fts_au AFTER UPDATE ON examples BEGIN
                        DELETE FROM examples_fts WHERE example_id = old.id;
                        INSERT INTO examples_fts(example_id, scene, problem, anti, example, why, domain)
                        VALUES (new.id, new.scene, new.problem, new.anti, new.example, new.why, new.domain);
                    END;
                    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
                    """
                )
                conn.commit()
            finally:
                conn.close()
            self._ready = True
        # 锁外导入，add() 里的 ensure() 此时会立即返回。
        self.import_inbox()

    # ── 写入 ──────────────────────────────────────────────────────────────

    @staticmethod
    def _ext_id(card: dict[str, str]) -> str:
        raw = "|".join(_norm(card.get(k, "")) for k in ("scene", "problem", "example", "why"))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]

    def _threat(self, card: dict[str, str]) -> Optional[str]:
        try:
            from tools.threat_patterns import first_threat_message

            joined = "\n".join(card.get(k, "") for k in _FIELDS)
            return first_threat_message(joined, scope="strict")
        except Exception:
            return None

    def add(self, card: dict[str, Any], *, origin: str = "tool") -> dict[str, Any]:
        self.ensure()
        clean = {k: _clip(_as_text(card.get(k)), 1200) for k in _FIELDS}
        if not clean["example"] or not clean["why"]:
            return {"ok": False, "error": "正例（example）和为什么（why）是必填的：没有理由的例子教不会东西。"}
        if threat := self._threat(clean):
            return {"ok": False, "error": f"内容被安全扫描拦下：{threat}"}
        try:
            weight = max(0.2, min(3.0, float(card.get("weight") or 1.0)))
        except Exception:
            weight = 1.0
        ext = _as_text(card.get("ext_id")) or self._ext_id(clean)
        conn = self._db()
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO examples(ext_id, domain, scene, problem, anti, example, why, source, "
                "weight, status, created_at) VALUES(?,?,?,?,?,?,?,?,?, 'active', ?)",
                (ext, clean["domain"], clean["scene"], clean["problem"], clean["anti"], clean["example"],
                 clean["why"], clean["source"], weight, time.time()),
            )
            conn.commit()
            if cur.rowcount == 0:
                row = conn.execute("SELECT id FROM examples WHERE ext_id=?", (ext,)).fetchone()
                return {"ok": True, "id": row["id"] if row else None, "duplicate": True}
            self._ledger(conn, "add", str(cur.lastrowid), {"origin": origin, "domain": clean["domain"]})
            return {"ok": True, "id": cur.lastrowid, "duplicate": False}
        finally:
            conn.close()

    def _ledger(self, conn: sqlite3.Connection, action: str, target: str, detail: Any) -> None:
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, action TEXT, target TEXT, detail TEXT)"
            )
            conn.execute(
                "INSERT INTO ledger(ts, action, target, detail) VALUES(?,?,?,?)",
                (time.time(), action, target, json.dumps(detail, ensure_ascii=False)),
            )
        except Exception:
            pass

    def import_inbox(self) -> dict[str, int]:
        self.ensure()
        if not self.inbox.exists():
            return {"files": 0, "added": 0}
        added = files = 0
        for path in sorted(self.inbox.glob("*.jsonl")):
            try:
                count = 0
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        card = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(card, dict) and self.add(card, origin=f"inbox:{path.name}").get("ok"):
                        count += 1
                files += 1
                added += count
                dest = self.processed / f"{int(time.time())}-{path.name}"
                path.replace(dest)
            except Exception as exc:
                logger.warning("example-library: inbox %s failed: %s", path.name, exc)
        return {"files": files, "added": added}

    # ── 检索 ──────────────────────────────────────────────────────────────

    def _fetch(self, conn: sqlite3.Connection, query: str, domain: str, include_retired: bool, budget: int):
        where = ["1=1"]
        params: list[Any] = []
        join = ""
        if not include_retired:
            where.append("e.status='active'")
        if domain:
            where.append("e.domain=?")
            params.append(domain)
        if query:
            match = _match_query(query)
            if match:
                join = (
                    "JOIN (SELECT example_id, bm25(examples_fts, 0.0, 3.0, 2.0, 1.0, 4.0, 3.0, 1.0) "
                    "AS rank FROM examples_fts WHERE examples_fts MATCH ?) x ON x.example_id=e.id"
                )
                params.insert(0, match)
            elif len(query) >= 1:
                like = _like(query)
                where.append("(e.scene LIKE ? ESCAPE '\\' OR e.problem LIKE ? ESCAPE '\\' "
                             "OR e.anti LIKE ? ESCAPE '\\' OR e.example LIKE ? ESCAPE '\\' "
                             "OR e.why LIKE ? ESCAPE '\\' OR e.domain LIKE ? ESCAPE '\\')")
                params.extend([like] * 6)
        order = "x.rank ASC" if join else "e.weight DESC, COALESCE(e.last_used, e.created_at) DESC"
        sql = (
            "SELECT e.* FROM examples e " + join + " WHERE " + " AND ".join(where) +
            " ORDER BY " + order + " LIMIT ?"
        )
        params.append(budget)
        return conn.execute(sql, params).fetchall(), bool(join)

    def _fetch_terms(
        self, conn: sqlite3.Connection, query: str, domain: str, include_retired: bool, budget: int,
    ):
        """短词兜底：trigram 索引查不到的两字词用 LIKE 再捞一遍。"""
        terms = _bigrams(query)
        if not terms:
            return []
        fields = ("scene", "problem", "anti", "example", "why", "domain")
        groups = []
        params: list[Any] = []
        for term in terms:
            like = _like(term)
            groups.append("(" + " OR ".join(f"e.{f} LIKE ? ESCAPE '\\'" for f in fields) + ")")
            params.extend([like] * len(fields))
        where = ["(" + " OR ".join(groups) + ")"]
        if not include_retired:
            where.append("e.status='active'")
        if domain:
            where.append("e.domain=?")
            params.append(domain)
        sql = (
            "SELECT e.* FROM examples e WHERE " + " AND ".join(where) +
            " ORDER BY e.weight DESC, COALESCE(e.last_used, e.created_at) DESC LIMIT ?"
        )
        params.append(budget)
        return conn.execute(sql, params).fetchall()

    def _effective_weight(self, row: sqlite3.Row) -> float:
        days = _day_span(row["last_used"] or row["created_at"])
        return float(row["weight"] or 0.0) * (0.5 ** (days / max(1.0, float(self._config["decay_days"]))))

    def recall(
        self, query: str = "", domain: str = "", limit: int = 3, include_retired: bool = False,
    ) -> dict[str, Any]:
        self.ensure()
        self.import_inbox()
        limit = max(1, min(int(limit or self._config["recall_limit"]), 10))
        budget = max(12, limit * 6)
        conn = self._db()
        try:
            q = (query or "").strip()
            rows, ranked = self._fetch(conn, q, domain.strip(), include_retired, budget)
            if q and len(rows) < budget:
                seen = {row["id"] for row in rows}
                extra = self._fetch_terms(
                    conn, q, domain.strip(), include_retired, budget - len(rows),
                )
                rows = list(rows) + [row for row in extra if row["id"] not in seen]
                ranked = True
            scored = []
            total = max(1, len(rows))
            for i, row in enumerate(rows):
                weight = self._effective_weight(row)
                relevance = (1.0 - i / total) if ranked else 0.6
                recency = 0.5 ** (_day_span(row["last_used"] or row["created_at"]) / 180.0)
                score = 0.6 * relevance + 0.3 * min(weight, 2.0) / 2.0 + 0.1 * recency
                scored.append((score, weight, row))
            scored.sort(key=lambda item: item[0], reverse=True)
            picked = scored[:limit]
            cards = []
            for score, weight, row in picked:
                cards.append(
                    {
                        "id": row["id"],
                        "domain": row["domain"],
                        "scene": row["scene"],
                        "problem": row["problem"],
                        "anti": row["anti"],
                        "example": row["example"],
                        "why": row["why"],
                        "source": row["source"],
                        "weight": round(weight, 2),
                        "score": round(score, 3),
                        "uses": row["uses"],
                        "date": _fmt_ts(row["created_at"]),
                    }
                )
                # 用过一次：权重轻微回升、衰减时钟重置；不越改越大。
                conn.execute(
                    "UPDATE examples SET uses=uses+1, last_used=?, weight=? WHERE id=?",
                    (time.time(), min(2.5, weight + 0.03), row["id"]),
                )
            conn.commit()
            return {
                "ok": True,
                "query": query,
                "domain": domain,
                "count": len(cards),
                "cards": cards,
                "text": self.render(cards),
            }
        finally:
            conn.close()

    @staticmethod
    def render(cards: list[dict[str, Any]]) -> str:
        blocks = []
        for card in cards:
            body = [f"[例子 #{card['id']}]" + (f"（{card['domain']}）" if card["domain"] else "")]
            if card["scene"]:
                body.append(f"场景：{card['scene']}")
            if card["problem"]:
                body.append(f"问题：{card['problem']}")
            if card["anti"]:
                body.append(f"反例：{card['anti']}")
            if card["example"]:
                body.append(f"正例：{card['example']}")
            body.append(f"为什么：{card['why']}")
            if card["source"]:
                body.append(f"来源：{card['source']}")
            blocks.append("\n".join(body))
        return "\n\n".join(blocks)

    # ── 反馈 ──────────────────────────────────────────────────────────────

    def feedback(self, example_id: Any, verdict: str, note: str = "") -> dict[str, Any]:
        self.ensure()
        try:
            eid = int(example_id)
        except Exception:
            return {"ok": False, "error": "example_id 必须是例子库返回的数字 id。"}
        verdict = (verdict or "").strip().lower()
        if verdict not in {"helpful", "unhelpful"}:
            return {"ok": False, "error": "verdict 只能是 helpful 或 unhelpful。"}
        conn = self._db()
        try:
            row = conn.execute("SELECT * FROM examples WHERE id=?", (eid,)).fetchone()
            if row is None:
                return {"ok": False, "error": f"没有 #{eid} 这条例子。"}
            current = self._effective_weight(row)
            if verdict == "helpful":
                weight = min(3.0, current + 0.2)
                status = "active"
                helped = int(row["helped"] or 0) + 1
                hurt = int(row["hurt"] or 0)
            else:
                weight = max(0.0, current - 0.35)
                status = "retired" if weight < float(self._config["retire_below"]) else row["status"]
                if status != "active":
                    status = "retired"
                helped = int(row["helped"] or 0)
                hurt = int(row["hurt"] or 0) + 1
            conn.execute(
                "UPDATE examples SET weight=?, helped=?, hurt=?, status=?, last_used=? WHERE id=?",
                (weight, helped, hurt, status, time.time(), eid),
            )
            self._ledger(conn, f"feedback:{verdict}", str(eid), {"note": _clip(note, 300), "weight": round(weight, 2)})
            conn.commit()
            return {"ok": True, "id": eid, "weight": round(weight, 2), "status": status}
        finally:
            conn.close()

    def status(self) -> dict[str, Any]:
        self.ensure()
        conn = self._db()
        try:
            total = conn.execute("SELECT COUNT(*) FROM examples").fetchone()[0]
            active = conn.execute("SELECT COUNT(*) FROM examples WHERE status='active'").fetchone()[0]
            domains = conn.execute(
                "SELECT domain, COUNT(*) AS n FROM examples WHERE status='active' GROUP BY domain ORDER BY n DESC"
            ).fetchall()
            top = conn.execute(
                "SELECT id, domain, example, weight, uses FROM examples WHERE status='active' "
                "ORDER BY weight DESC, uses DESC LIMIT 5"
            ).fetchall()
        finally:
            conn.close()
        return {
            "ok": True,
            "total": total,
            "active": active,
            "domains": [{"domain": r["domain"] or "(未分领域)", "count": r["n"]} for r in domains],
            "top": [dict(r) for r in top],
        }

    # ── 工具 / 钩子 ───────────────────────────────────────────────────────

    def tool_recall(self, args: dict[str, Any], **_kw) -> str:
        try:
            res = self.recall(
                query=_as_text(args.get("query")),
                domain=_as_text(args.get("domain")),
                limit=int(args.get("limit") or self._config["recall_limit"]),
                include_retired=bool(args.get("include_retired")),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def tool_add(self, args: dict[str, Any], **_kw) -> str:
        try:
            return json.dumps(self.add(args), ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def tool_feedback(self, args: dict[str, Any], **_kw) -> str:
        try:
            res = self.feedback(
                args.get("example_id") or args.get("id"),
                _as_text(args.get("verdict")),
                _as_text(args.get("note")),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def tool_status(self, args: dict[str, Any] | None = None, **_kw) -> str:
        try:
            return json.dumps(self.status(), ensure_ascii=False, indent=2)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)

    def pre_llm_call(self, user_message: Any = "", **_kw) -> Optional[dict[str, str]]:
        """Only when the person is explicitly asking for a comparable case.

        每句话都塞例子会把上下文变成噪音；这里只认“例子/案例/以前怎么”
        这类明确的请求，而且注满上限就停。"""
        try:
            if not self._config.get("enabled", True):
                return None
            msg = _as_text(user_message)
            if len(msg) < int(self._config["inject_min_chars"]):
                return None
            if not any(k and k in msg for k in self._config["inject_keywords"]):
                return None
            res = self.recall(msg, limit=int(self._config["inject_limit"]))
            if not res.get("cards"):
                return None
            text = (
                "【例子库】下面是从以前真实案例里翻到的，带有当时的理由，供参考，不是规矩：\n"
                + res["text"]
            )
            cap = int(self._config["inject_max_chars"])
            if len(text) > cap:
                text = text[: max(0, cap - 1)] + "…"
            return {"context": text}
        except Exception as exc:
            logger.debug("example-library: inject skipped: %s", exc)
            return None

    def on_session_end(self, session_id: str = "", **_kw) -> None:
        try:
            if session_id:
                self.import_inbox()
        except Exception as exc:
            logger.debug("example-library: session end import failed: %s", exc)

    def command(self, raw: str) -> str:
        raw = (raw or "").strip()
        if not raw:
            return json.dumps(self.status(), ensure_ascii=False, indent=2)
        try:
            return json.dumps(self.recall(raw, limit=5), ensure_ascii=False, indent=2)
        except Exception as exc:
            return f"例子库出错：{type(exc).__name__}: {exc}"
