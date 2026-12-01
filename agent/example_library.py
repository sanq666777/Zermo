"""Markdown example cards + rebuildable index (Phase 5 core).

The example-library plugin's SQLite is no longer the truth. Each card is one Markdown
file with YAML front matter and Chinese section headings; ``examples/index.db`` is a
cache that can be deleted and rebuilt. Cards live in three buckets:

* ``mistakes/`` — the bot's own mistakes and rejected approaches (recalled first);
* ``own/`` — approaches that worked and the user approved;
* ``external/`` — imported public examples, read-only, with source and license.

Retrieval scores by text match, bucket priority, weight and feedback (hits/rejects).
``distill()`` merges near-duplicate cards inside ``own/`` and ``mistakes/`` by moving
the weaker file to ``examples/archive/`` with ``status: merged`` — never deleting it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import unicodedata
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from agent.memory_index import search_tokens, similarity

logger = logging.getLogger(__name__)

BUCKETS = ("mistakes", "own", "external")
_BUCKET_BONUS = {"mistakes": 1.8, "own": 0.25, "external": 0.0}
_WEIGHT_WORDS = {"high": 1.6, "normal": 1.0, "medium": 1.0, "low": 0.6}

_FIELDS = ("scene", "problem", "anti", "example", "why", "alternative", "switch",
           "pitfall", "result", "boundary", "source", "license", "images")
_FIELD_LABELS = {
    "scene": "场景", "problem": "问题", "anti": "反例", "example": "正例",
    "why": "为什么", "alternative": "备选做法", "switch": "什么时候改用备选",
    "pitfall": "踩过的坑", "result": "结果数据", "boundary": "适用边界",
    "source": "来源", "license": "许可", "images": "图片",
}
_ALIASES = {
    "场景": "scene", "scene": "scene", "context": "scene",
    "问题": "problem", "problem": "problem",
    "反例": "anti", "anti": "anti", "bad": "anti", "wrong": "anti",
    "正例": "example", "example": "example", "good": "example",
    "为什么": "why", "why": "why", "reason": "why",
    "备选做法": "alternative", "alternative": "alternative",
    "什么时候改用备选": "switch", "switch": "switch",
    "踩过的坑": "pitfall", "pitfall": "pitfall", "pitfalls": "pitfall",
    "结果数据": "result", "result": "result", "data": "result",
    "适用边界": "boundary", "boundary": "boundary",
    "来源": "source", "source": "source",
    "许可": "license", "license": "license",
    "图片": "images", "images": "images", "image": "images",
}
MAX_CARD_CHARS = 1200


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip() if not isinstance(value, str) else value.strip()


def _clip(text: str, limit: int = MAX_CARD_CHARS) -> str:
    text = _as_text(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", " ", text).strip()


def _scalar(value: Any, default: float = 1.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    word = _norm(str(value))
    if word in _WEIGHT_WORDS:
        return _WEIGHT_WORDS[word]
    with suppress(ValueError):
        return float(word)
    return default


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    meta: dict[str, str] = {}
    end = None
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            end = index
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        if key:
            meta[key] = value.strip().strip('"').strip("'")
    if end is None:
        return {}, text
    return meta, "\n".join(lines[end + 1:])


def _parse_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: Optional[str] = None
    for line in body.splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            title = match.group(1).strip()
            parts = re.split(r"[:：]", title, maxsplit=1)
            head = parts[0]
            inline = parts[1] if len(parts) > 1 else ""
            key = _ALIASES.get(_norm(head)) or _ALIASES.get(_norm(title))
            current = key
            if not key:
                continue
            sections[key] = inline.strip()
            continue
        if current:
            sections[current] = (sections.get(current, "") + "\n" + line).strip()
    return sections


def parse_card(text: str, *, bucket: str, path: str = "") -> Optional[dict[str, Any]]:
    meta, body = _parse_frontmatter(text)
    sections = _parse_sections(body)
    card: dict[str, Any] = {key: _clip(sections.get(key, "")) for key in _FIELDS}
    card["example"] = card["example"] or _clip(meta.get("example", ""))
    card["why"] = card["why"] or _clip(meta.get("why", ""))
    if not card["example"] or not card["why"]:
        return None
    raw_id = _as_text(meta.get("id")) or hashlib.sha1(
        "|".join(_norm(card[key]) for key in ("scene", "problem", "example", "why")).encode("utf-8")
    ).hexdigest()[:20]
    card.update({
        "id": raw_id,
        "uid": f"{bucket}:{raw_id}",
        "bucket": bucket,
        "path": path,
        "domain": _as_text(meta.get("domain")) or card.get("domain", ""),
        "weight": max(0.0, min(3.0, _scalar(meta.get("weight"), 1.0))),
        "hits": int(_scalar(meta.get("hits"), 0) or 0),
        "rejects": int(_scalar(meta.get("rejects"), 0) or 0),
        "status": (_norm(meta.get("status")) or "active"),
        "license": _as_text(meta.get("license")) or card.get("license", ""),
        "source": card.get("source") or _as_text(meta.get("source")),
        "created": _as_text(meta.get("created")),
    })
    return card


def render_cards(cards: Iterable[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for card in cards:
        title = f"[例子 {card['id']}]" + (f"（{card['domain']}）" if card.get("domain") else "")
        if card.get("bucket") == "mistakes":
            title += " · 错题"
        lines = [title]
        for key in ("scene", "problem", "anti", "example", "why", "alternative",
                    "switch", "pitfall", "result", "boundary", "source", "license"):
            if card.get(key):
                lines.append(f"{_FIELD_LABELS[key]}：{card[key]}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@dataclass
class ExampleLibrary:
    home: Path
    shared_home: Optional[Path] = None
    root: Path = field(init=False)
    index_path: Path = field(init=False)
    _shared: Optional["ExampleLibrary"] = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.home = Path(self.home)
        self.root = self.home / "examples"
        self.index_path = self.root / "index.db"
        self._ready = False
        if self.shared_home is None:
            # A profile under ``<root>/profiles/<name>`` also sees the launch profile's
            # example library; the root profile itself is the shared library.
            if self.home.parent.name == "profiles":
                self.shared_home = self.home.parent.parent
        elif Path(self.shared_home) == self.home:
            self.shared_home = None
        if self.shared_home is not None:
            self.shared_home = Path(self.shared_home)
            if self.shared_home != self.home:
                self._shared = ExampleLibrary(self.shared_home)

    # -- files -------------------------------------------------------------
    def _bucket_dir(self, bucket: str) -> Path:
        return self.root / bucket

    def _card_files(self) -> list[tuple[str, Path]]:
        files: list[tuple[str, Path]] = []
        for bucket in BUCKETS:
            folder = self._bucket_dir(bucket)
            if folder.is_dir():
                files.extend((bucket, p) for p in sorted(folder.glob("*.md")))
        return files

    def _fingerprint(self, files: list[tuple[str, Path]]) -> dict[str, list[Any]]:
        out: dict[str, list[Any]] = {}
        for _, path in files:
            with suppress(OSError):
                stat = path.stat()
                out[str(path)] = [stat.st_mtime, stat.st_size]
        return out

    def load_cards(self) -> tuple[list[dict[str, Any]], list[str]]:
        cards: list[dict[str, Any]] = []
        skipped: list[str] = []
        seen: set[str] = set()
        for bucket, path in self._card_files():
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                skipped.append(f"{path.name}: {exc}")
                continue
            card = parse_card(text, bucket=bucket, path=str(path))
            if card is None:
                skipped.append(f"{path.name}: 缺少正例或为什么")
                continue
            uid = card["uid"]
            if uid in seen:
                suffix = 2
                while f"{uid}-{suffix}" in seen:
                    suffix += 1
                uid = f"{uid}-{suffix}"
                card["uid"] = uid
            seen.add(uid)
            cards.append(card)
        return cards, skipped

    # -- index -------------------------------------------------------------
    def is_stale(self) -> bool:
        if not self.index_path.exists():
            return True
        files = self._card_files()
        try:
            conn = sqlite3.connect(str(self.index_path), timeout=2.0)
            try:
                self._schema(conn)
                stored = {row[0]: [row[1], row[2]] for row in conn.execute("SELECT * FROM files")}
                return stored != self._fingerprint(files)
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            return True

    def ensure(self, *, force: bool = False) -> bool:
        if self._ready and not force:
            return True
        try:
            self._prepare_dirs()
            if force or self.is_stale():
                self.rebuild()
            self._ready = True
            self.import_inbox()
            return True
        except Exception as exc:
            logger.warning("example library unavailable (%s); recall stays empty", exc)
            return False

    def _prepare_dirs(self) -> None:
        for bucket in BUCKETS:
            self._bucket_dir(bucket).mkdir(parents=True, exist_ok=True)
        (self.root / "inbox").mkdir(parents=True, exist_ok=True)
        (self.root / "archive").mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER);
            CREATE TABLE IF NOT EXISTS cards(
                rowid INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE, id TEXT, bucket TEXT,
                path TEXT, domain TEXT, scene TEXT, problem TEXT, anti TEXT, example TEXT,
                why TEXT, alternative TEXT, switch TEXT, pitfall TEXT, result TEXT,
                boundary TEXT, source TEXT, license TEXT, images TEXT,
                weight REAL, hits INTEGER, rejects INTEGER, status TEXT, created TEXT);
            CREATE INDEX IF NOT EXISTS cards_bucket ON cards(bucket, status);
            CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(body, tokens);
            """
        )

    def rebuild(self) -> None:
        self._prepare_dirs()
        cards, skipped = self.load_cards()
        for item in skipped:
            logger.info("example card skipped: %s", item)
        tmp = self.index_path.with_suffix(".db.tmp")
        with suppress(OSError):
            tmp.unlink()
        conn = sqlite3.connect(str(tmp), timeout=2.0)
        try:
            self._schema(conn)
            for card in cards:
                body = " ".join(str(card.get(key, "")) for key in
                                ("scene", "problem", "anti", "example", "why", "domain", "source"))
                cursor = conn.execute(
                    "INSERT OR REPLACE INTO cards(uid,id,bucket,path,domain,scene,problem,anti,example,"
                    "why,alternative,switch,pitfall,result,boundary,source,license,images,weight,hits,"
                    "rejects,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (card["uid"], card["id"], card["bucket"], card["path"], card["domain"],
                     card["scene"], card["problem"], card["anti"], card["example"], card["why"],
                     card["alternative"], card["switch"], card["pitfall"], card["result"],
                     card["boundary"], card["source"], card["license"], card["images"],
                     card["weight"], card["hits"], card["rejects"], card["status"], card["created"]))
                conn.execute("INSERT INTO fts(rowid, body, tokens) VALUES(?,?,?)",
                             (cursor.lastrowid, body, search_tokens(body)))
            for path, (mtime, size) in self._fingerprint(self._card_files()).items():
                conn.execute("INSERT OR REPLACE INTO files(path, mtime, size) VALUES(?,?,?)",
                             (path, mtime, size))
            conn.commit()
        finally:
            conn.close()
        os.replace(tmp, self.index_path)
        self._write_index(cards)

    def _write_index(self, cards: list[dict[str, Any]]) -> None:
        lines = ["# 例子库", "", "> 自动生成，改卡请改 `examples/<bucket>/*.md`。", ""]
        for bucket, title in (("mistakes", "错题"), ("own", "好例"), ("external", "外部参考")):
            group = [c for c in cards if c["bucket"] == bucket]
            lines.append(f"## {title}（{len(group)}）")
            if not group:
                lines.extend(["", "（空）", ""])
                continue
            lines.extend(["", "| id | 场景 | 领域 | 权重 | 命中/被否 | 状态 |",
                          "|---|---|---|---|---|---|"])
            for card in group:
                scene = (card.get("scene") or "").replace("|", "\\|")[:60]
                lines.append(f"| {card['id']} | {scene} | {card.get('domain', '')} | "
                             f"{card['weight']:.2f} | {card['hits']}/{card['rejects']} | {card['status']} |")
            lines.append("")
        with suppress(OSError):
            (self.root / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # -- recall ------------------------------------------------------------
    def _load_rows(self, query: str, tokens: list[str], *, domain: str, bucket: str,
                   include_retired: bool) -> list[sqlite3.Row]:
        """Rows from this library's index; a stale index rebuilds once."""
        if not self.ensure():
            return []
        try:
            conn = sqlite3.connect(str(self.index_path), timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                return self._query(conn, query, tokens, domain=domain, bucket=bucket,
                                   include_retired=include_retired)
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            self.rebuild()
            conn = sqlite3.connect(str(self.index_path), timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                return self._query(conn, query, tokens, domain=domain, bucket=bucket,
                                   include_retired=include_retired)
            finally:
                conn.close()

    def recall(self, query: str = "", *, domain: str = "", bucket: str = "", limit: int = 3,
               include_retired: bool = False) -> dict[str, Any]:
        if not self.ensure():
            return {"ok": False, "count": 0, "cards": [], "text": ""}
        limit = max(1, min(int(limit or 3), 10))
        tokens = search_tokens(query).split() if query.strip() else []
        rows = [dict(row, _own=1) for row in self._load_rows(
            query, tokens, domain=domain, bucket=bucket, include_retired=include_retired)]
        if self._shared is not None:
            try:
                rows.extend(dict(row, _own=0) for row in self._shared._load_rows(
                    query, tokens, domain=domain, bucket=bucket, include_retired=include_retired))
            except Exception:
                logger.debug("shared example library unavailable", exc_info=True)
        # The same card reachable from both libraries is one card; the own copy wins.
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            key = (row.get("bucket", ""), row.get("id", ""))
            if key in seen:
                continue
            seen.add(key)
            merged.append(row)
        picked = self._rank(merged)[:limit]
        cards = [dict(row) for row in picked]
        return {"ok": True, "query": query, "count": len(cards), "cards": cards,
                "text": render_cards(cards)}

    def _query(self, conn: sqlite3.Connection, query: str, tokens: list[str], *,
               domain: str, bucket: str, include_retired: bool) -> list[sqlite3.Row]:
        where: list[str] = []
        params: list[Any] = []
        if query.strip() and tokens:
            match = " OR ".join(f'"{token}"' for token in tokens)
            join = "JOIN (SELECT rowid, -bm25(fts) AS rank FROM fts WHERE fts MATCH ?) x ON x.rowid=c.rowid"
            params.append(match)
        elif query.strip():
            join = ""
            like = "%" + query.strip() + "%"
            where.append("(c.scene LIKE ? OR c.problem LIKE ? OR c.example LIKE ? OR c.why LIKE ? "
                         "OR c.domain LIKE ?)")
            params.extend([like] * 5)
        else:
            join = ""
        if not include_retired:
            where.append("c.status='active'")
        if domain:
            where.append("c.domain=?")
            params.append(domain)
        if bucket:
            where.append("c.bucket=?")
            params.append(bucket)
        order = "x.rank DESC" if join else "c.weight DESC, c.hits DESC"
        sql = (f"SELECT c.*, {('x.rank' if join else '0')} AS rank FROM cards c {join} "
               f"WHERE {' AND '.join(where) if where else '1=1'} ORDER BY {order} LIMIT 60")
        return list(conn.execute(sql, params))

    @staticmethod
    def _rank(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        scored = []
        for row in rows:
            rank = float(row.get("rank") or 0.0)
            weight = float(row.get("weight") or 0.0)
            bucket = row.get("bucket") or ""
            score = rank * (0.7 + 0.3 * min(weight, 3.0))
            score += _BUCKET_BONUS.get(bucket, 0.0)
            score += min(int(row.get("hits") or 0), 20) * 0.02
            score -= min(int(row.get("rejects") or 0), 20) * 0.06
            if bucket == "mistakes":
                score += 0.0001  # stable tiebreak: mistakes before anything else
            if row.get("_own"):
                score += 0.15  # this bot's own card beats the shared library at the same fit
            scored.append((score, rank, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [row for _, _, row in scored]

    def recall_text(self, query: str, *, limit: int = 2) -> str:
        if not query or not query.strip():
            return ""
        result = self.recall(query, limit=limit)
        return result.get("text", "") if result.get("ok") else ""

    # -- write -------------------------------------------------------------
    def _threat(self, card: dict[str, Any]) -> Optional[str]:
        try:
            from tools.threat_patterns import first_threat_message

            joined = "\n".join(str(card.get(key, "")) for key in _FIELDS)
            return first_threat_message(joined, scope="strict")
        except Exception:
            return None

    def _path_for(self, bucket: str, raw_id: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw_id).strip("-") or hashlib.sha1(
            raw_id.encode("utf-8")).hexdigest()[:12]
        return self._bucket_dir(bucket) / f"{safe}.md"

    @staticmethod
    def _render_card(card: dict[str, Any]) -> str:
        lines = ["---",
                 f"id: {card['id']}",
                 f"domain: {card.get('domain', '')}",
                 f"weight: {float(card.get('weight', 1.0)):.2f}",
                 f"hits: {int(card.get('hits', 0))}",
                 f"rejects: {int(card.get('rejects', 0))}",
                 f"status: {card.get('status', 'active')}",
                 f"license: {card.get('license', '')}",
                 f"source: {card.get('source', '')}",
                 f"created: {card.get('created') or date.today().isoformat()}",
                 "---", ""]
        for key in _FIELDS:
            value = _clip(str(card.get(key, "")))
            if value:
                lines.extend([f"## {_FIELD_LABELS[key]}：{value}", ""])
        return "\n".join(lines).rstrip() + "\n"

    def add(self, card: dict[str, Any], *, bucket: str = "own") -> dict[str, Any]:
        if bucket not in ("own", "mistakes"):
            return {"ok": False, "error": "新卡只能写进 own 或 mistakes；external 只读。"}
        clean = {key: _clip(_as_text(card.get(key))) for key in _FIELDS}
        clean["domain"] = _as_text(card.get("domain")) or clean.get("domain", "")
        if not clean["example"] or not clean["why"]:
            return {"ok": False, "error": "正例（example）和为什么（why）是必填的。"}
        if threat := self._threat(clean):
            return {"ok": False, "error": f"内容被安全扫描拦下：{threat}"}
        if not self.ensure():
            return {"ok": False, "error": "例子库不可用。"}
        existing = self._duplicate_match(clean, bucket)
        if existing is not None:
            self._absorb(existing, clean, incoming=card)
            return {"ok": True, "id": existing["id"], "path": existing["path"],
                    "duplicate": True, "merged": True}
        raw_id = _as_text(card.get("id")) or hashlib.sha1(
            "|".join(_norm(clean[key]) for key in ("scene", "problem", "example", "why")).encode("utf-8")
        ).hexdigest()[:20]
        clean.update({
            "id": raw_id, "weight": max(0.2, min(3.0, _scalar(card.get("weight"), 1.0))),
            "hits": int(_scalar(card.get("hits"), 0) or 0),
            "rejects": int(_scalar(card.get("rejects"), 0) or 0),
            "status": "active", "created": date.today().isoformat(),
            "source": clean.get("source") or _as_text(card.get("source")),
            "license": clean.get("license") or _as_text(card.get("license")),
        })
        path = self._path_for(bucket, raw_id)
        if path.exists():
            return {"ok": True, "id": raw_id, "path": str(path), "duplicate": True}
        path.write_text(self._render_card(clean), encoding="utf-8", newline="\n")
        self.rebuild()
        return {"ok": True, "id": raw_id, "path": str(path), "duplicate": False}

    def feedback(self, uid: Any, verdict: str, note: str = "") -> dict[str, Any]:
        if not self.ensure():
            return {"ok": False, "error": "例子库不可用。"}
        row = self._find(str(uid or ""))
        if row is None:
            return {"ok": False, "error": f"没有 {uid} 这张卡。"}
        if row["bucket"] == "external":
            return {"ok": False, "error": "external 例子只读；反馈只记在自己的卡上。"}
        verdict = _norm(verdict)
        if verdict not in {"helpful", "unhelpful"}:
            return {"ok": False, "error": "verdict 只能是 helpful 或 unhelpful。"}
        path = Path(row["path"])
        try:
            meta, body = _parse_frontmatter(path.read_text(encoding="utf-8-sig"))
            sections = _parse_sections(body)
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "error": f"读卡失败：{exc}"}
        weight = float(row["weight"] or 0.0)
        hits, rejects = int(row["hits"] or 0), int(row["rejects"] or 0)
        if verdict == "helpful":
            weight = min(3.0, weight + 0.2)
            hits += 1
        else:
            weight = max(0.0, weight - 0.35)
            rejects += 1
            if rejects >= 3:
                weight *= 0.7  # repeatedly rejected cards fade faster
        status = "retired" if rejects >= 3 and weight < 0.2 else "active"
        card = {key: sections.get(key, "") for key in _FIELDS}
        card.update({
            "id": row["id"], "domain": row["domain"], "weight": weight, "hits": hits,
            "rejects": rejects, "status": status, "created": meta.get("created", ""),
            "license": meta.get("license", ""), "source": meta.get("source", ""),
        })
        path.write_text(self._render_card(card), encoding="utf-8", newline="\n")
        self.rebuild()
        logger.info("[example-score] uid=%s verdict=%s weight=%.2f status=%s",
                    row["uid"], verdict, weight, status)
        return {"ok": True, "uid": row["uid"], "weight": round(weight, 2), "status": status,
                "note": _clip(note, 300)}

    def _find(self, uid: str) -> Optional[sqlite3.Row]:
        conn = sqlite3.connect(str(self.index_path), timeout=2.0)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM cards WHERE uid=?", (uid,)).fetchone()
            if row is None and ":" not in uid:
                matches = conn.execute("SELECT * FROM cards WHERE id=?", (uid,)).fetchall()
                row = matches[0] if len(matches) == 1 else None
            return row
        finally:
            conn.close()

    # -- duplicates --------------------------------------------------------
    @staticmethod
    def _same_lesson(card: dict[str, Any], other: dict[str, Any]) -> bool:
        """Two cards teaching the same lesson, even when one paraphrases the other or carries
        extra sections. Conservative: the scene+problem must nearly match, and either the
        concrete move or the reason must overlap too."""
        def field(item, key):
            return str(item.get(key) or "").strip()

        if not (field(card, "scene") and field(other, "scene")):
            return False
        scene_problem = similarity(
            field(card, "scene") + " " + field(card, "problem"),
            field(other, "scene") + " " + field(other, "problem"))
        if scene_problem < 0.78:
            return False
        return (similarity(field(card, "example"), field(other, "example")) >= 0.45
                or similarity(field(card, "why"), field(other, "why")) >= 0.62)

    def _duplicate_match(self, clean: dict[str, str], bucket: str) -> Optional[dict[str, Any]]:
        cards, _ = self.load_cards()
        best = None
        for row in cards:
            if row["bucket"] != bucket or row.get("status") == "merged":
                continue
            if self._same_lesson(clean, row):
                if best is None or (row.get("weight") or 0) > (best.get("weight") or 0):
                    best = row
        return best

    def _absorb(self, existing: dict[str, Any], clean: dict[str, str],
                incoming: Optional[dict[str, Any]] = None) -> None:
        """Fill blanks on the kept card and append genuinely new optional detail to it."""
        path = Path(existing["path"])
        try:
            meta, body = _parse_frontmatter(path.read_text(encoding="utf-8-sig"))
            sections = _parse_sections(body)
        except (OSError, UnicodeDecodeError):
            return
        incoming = incoming or {}
        existing["hits"] = int(existing.get("hits") or 0) + int(_scalar(incoming.get("hits"), 0) or 0)
        existing["rejects"] = int(existing.get("rejects") or 0) + int(_scalar(incoming.get("rejects"), 0) or 0)
        existing["weight"] = max(float(existing.get("weight") or 1.0),
                                 _scalar(incoming.get("weight"), 1.0) or 1.0)
        changed = bool(incoming.get("hits") or incoming.get("rejects"))
        for key in _FIELDS:
            incoming = (clean.get(key) or "").strip()
            if not incoming:
                continue
            current = (sections.get(key) or "").strip()
            if not current:
                sections[key] = incoming
                changed = True
            elif key in ("anti", "alternative", "switch", "pitfall", "result", "boundary"):
                if _norm(incoming) not in _norm(current):
                    sections[key] = current + "；" + incoming
                    changed = True
        if not changed:
            return
        card = {key: sections.get(key, "") for key in _FIELDS}
        card.update({
            "id": existing["id"], "domain": existing.get("domain", ""),
            "weight": existing.get("weight", 1.0), "hits": existing.get("hits", 0),
            "rejects": existing.get("rejects", 0), "status": "active",
            "created": meta.get("created", ""), "license": meta.get("license", ""),
            "source": meta.get("source", ""),
        })
        path.write_text(self._render_card(card), encoding="utf-8", newline="\n")
        self.rebuild()

    # -- distillation ------------------------------------------------------
    def distill(self) -> dict[str, Any]:
        """Merge near-duplicate cards inside own/mistakes; weaker cards move to archive/."""
        if not self.ensure():
            return {"ok": False, "merged": 0}
        cards, _ = self.load_cards()
        merged: list[dict[str, str]] = []
        for bucket in ("mistakes", "own"):
            group = [c for c in cards if c["bucket"] == bucket and c["status"] != "merged"]
            group.sort(key=lambda c: (c["weight"], c["hits"]), reverse=True)
            kept: list[dict[str, Any]] = []
            for card in group:
                winner = None
                text = " ".join(str(card.get(key, "")) for key in ("scene", "problem", "example", "why"))
                compact = "".join(ch for ch in _norm(text) if ch.isalnum())
                for candidate in kept:
                    other = " ".join(str(candidate.get(key, "")) for key in
                                     ("scene", "problem", "example", "why"))
                    other_compact = "".join(ch for ch in _norm(other) if ch.isalnum())
                    overlap = similarity(text, other)
                    if compact and other_compact and (
                            compact in other_compact or other_compact in compact):
                        overlap = max(overlap, 0.9)
                    if overlap >= 0.82 or self._same_lesson(card, candidate):
                        winner = candidate
                        break
                if winner is None:
                    kept.append(card)
                    continue
                winner["hits"] += card["hits"]
                winner["rejects"] += card["rejects"]
                self._merge_into(winner, card)
                merged.append({"kept": winner["uid"], "merged": card["uid"]})
        if merged:
            self.rebuild()
        return {"ok": True, "merged": len(merged), "pairs": merged}

    def _merge_into(self, winner: dict[str, Any], loser: dict[str, Any]) -> None:
        winner_path = Path(winner["path"])
        with suppress(OSError, UnicodeDecodeError):
            meta, body = _parse_frontmatter(winner_path.read_text(encoding="utf-8-sig"))
            sections = _parse_sections(body)
            card = {key: sections.get(key, "") for key in _FIELDS}
            card.update({
                "id": winner["id"], "domain": winner["domain"], "weight": winner["weight"],
                "hits": winner["hits"], "rejects": winner["rejects"], "status": "active",
                "created": meta.get("created", ""), "license": meta.get("license", ""),
                "source": meta.get("source", ""),
            })
            winner_path.write_text(self._render_card(card), encoding="utf-8", newline="\n")
        loser_path = Path(loser["path"])
        archive = self.root / "archive"
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / f"{loser['bucket']}-{loser['id']}.md"
        with suppress(OSError, UnicodeDecodeError):
            text = loser_path.read_text(encoding="utf-8-sig")
            meta, body = _parse_frontmatter(text)
            meta.update({"status": "merged", "merged_into": winner["id"],
                         "merged_at": date.today().isoformat()})
            head = ["---"] + [f"{key}: {value}" for key, value in meta.items()] + ["---", ""]
            target.write_text("\n".join(head) + body.lstrip("\n"), encoding="utf-8", newline="\n")
            loser_path.unlink()

    def retire_negative(self) -> dict[str, Any]:
        """Move cards that keep failing (rejects >= 3 and more rejects than hits) to ``archive/``.

        Called from the sleep pass: an example that was injected and then corrected three
        times is teaching the wrong thing, so it leaves the recall pool but is never
        deleted — the archive keeps it for a human to inspect.
        """
        if not self.ensure():
            return {"ok": False, "retired": 0}
        cards, _ = self.load_cards()
        archive = self.root / "archive"
        retired: list[str] = []
        for card in cards:
            if card["bucket"] == "external" or card.get("status") != "active":
                continue
            rejects, hits = int(card.get("rejects") or 0), int(card.get("hits") or 0)
            if rejects < 3 or rejects <= hits:
                continue
            path = Path(card["path"])
            try:
                meta, body = _parse_frontmatter(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError):
                continue
            meta.update({"status": "retired", "retired_at": date.today().isoformat()})
            archive.mkdir(parents=True, exist_ok=True)
            target = archive / f"{card['bucket']}-{card['id']}.md"
            head = ["---"] + [f"{key}: {value}" for key, value in meta.items()] + ["---", ""]
            with suppress(OSError):
                target.write_text("\n".join(head) + body.lstrip("\n"), encoding="utf-8", newline="\n")
                path.unlink()
                retired.append(card["uid"])
        if retired:
            self.rebuild()
        return {"ok": True, "retired": len(retired), "cards": retired}

    # -- inbox -------------------------------------------------------------
    def import_inbox(self) -> dict[str, int]:
        inbox = self.root / "inbox"
        if not inbox.is_dir():
            return {"files": 0, "added": 0}
        processed = inbox / "processed"
        processed.mkdir(exist_ok=True)
        files = added = 0
        for path in sorted(inbox.glob("*.jsonl")):
            count = 0
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    with suppress(json.JSONDecodeError):
                        card = json.loads(line)
                        if isinstance(card, dict) and self.add(card, bucket="own").get("ok"):
                            count += 1
                files += 1
                added += count
                path.replace(processed / f"{int(datetime.now().timestamp())}-{path.name}")
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning("example inbox %s failed: %s", path.name, exc)
        return {"files": files, "added": added}

    # -- status ------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        self.ensure()
        cards, skipped = self.load_cards()
        counts = {bucket: sum(1 for c in cards if c["bucket"] == bucket) for bucket in BUCKETS}
        return {"ok": True, "root": str(self.root), "cards": len(cards), "by_bucket": counts,
                "skipped": skipped[:10], "index": str(self.index_path)}


__all__ = ["BUCKETS", "ExampleLibrary", "parse_card", "render_cards"]
