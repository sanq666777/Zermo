"""File-first memory index and entry helpers (Phase 5 core).

The Markdown files are the truth: ``memories/MEMORY.md``, ``memories/USER.md``, the
daily notes under ``memories/daily/`` and the superseded entries under
``memories/archive/``.  ``memories/index.db`` is only a rebuildable SQLite/FTS cache;
deleting it loses nothing and the next load recreates it from the files.

This module also owns the small text policies the write path needs:

* optional trailing metadata on an entry (``<!-- mem kind=... domain=... -->``);
* near-duplicate detection so a corrected fact replaces the old wording instead of
  sitting beside it;
* the archive line written before an entry is replaced or removed.

Nothing here raises on index trouble: a locked or corrupt index degrades to "no
recall" and the memory files keep working.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

# Rebuilds of one memories dir are serialized: two threads writing the same index.db tmp file
# collide on Windows (WinError 32) and the loser leaves recall empty.
_DIR_LOCKS: dict[str, threading.RLock] = {}
_DIR_LOCKS_GUARD = threading.Lock()


def _dir_lock(path: Path) -> threading.RLock:
    key = str(path).lower()
    with _DIR_LOCKS_GUARD:
        return _DIR_LOCKS.setdefault(key, threading.RLock())

ENTRY_DELIMITER = "\n§\n"
META_RE = re.compile(r"\s*<!--\s*mem\b(?P<body>[^>]*)-->\s*$", re.IGNORECASE)

# Protected entries are never auto-superseded by a near-duplicate: they are the
# settled core, and losing one silently is worse than keeping a near-copy.
PROTECTED_PREFIXES = ("[钉]", "[核心]", "[钉死]", "[不可删]")
_PROTECTED_WEIGHTS = {"core", "pinned", "钉", "核心"}
# Zero fork: "promise" and "shared" (things lived through together) join "relationship" and
# "decision" as what is between the person and the agent; they rank and sink like the
# rules DEEP.md gives for 拍板过的事 and 核心相处结论.
_KIND_WEIGHT = {"open": 2.2, "correction": 2.0, "promise": 1.8, "preference": 1.5, "decision": 1.4,
                "shared": 1.35, "relationship": 1.3, "person": 1.25, "method": 1.2, "place": 1.1,
                "fact": 1.0, "event": 0.9, "routine": 0.8}
_ACTIVITY_HALF_LIFE_DAYS = 3.0


def _emotion_strength(entry: str) -> float:
    """Signed strength of an ``emo=`` tag (metadata or inline), as 0..1."""
    _body, meta = split_meta(entry)
    raw = meta.get("emo")
    if raw:
        try:
            return abs(float(raw))
        except ValueError:
            pass
    best = 0.0
    for match in re.finditer(r"emo=(-?\d+(?:\.\d+)?)", entry or ""):
        try:
            best = max(best, abs(float(match.group(1))))
        except ValueError:
            continue
    return best


# ---------------------------------------------------------------------------
# Entry parsing
# ---------------------------------------------------------------------------

def _parse_meta_pairs(raw: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for token in (raw or "").split():
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        key = key.strip().lower()
        if key:
            pairs[key] = value.strip().strip('"').strip("'")
    return pairs


def split_meta(entry: str) -> tuple[str, dict[str, str]]:
    """Return ``(body, meta)``; the metadata comment is optional and stripped."""
    match = META_RE.search(entry or "")
    if not match:
        return (entry or "").strip(), {}
    return entry[: match.start()].rstrip(), _parse_meta_pairs(match.group("body"))


def entry_kind(entry: str) -> str:
    kind = split_meta(entry)[1].get("kind", "").lower()
    return kind if kind in _KIND_WEIGHT else "fact"


def entry_weight(entry: str) -> str:
    return split_meta(entry)[1].get("weight", "").lower()


def is_protected(entry: str) -> bool:
    body, meta = split_meta(entry)
    if body.startswith(PROTECTED_PREFIXES):
        return True
    return meta.get("weight", "").lower() in _PROTECTED_WEIGHTS or meta.get("pinned", "").lower() in {"1", "true", "yes"}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    # Keep letters/digits/CJK, drop whitespace and punctuation so re-wrapped or
    # re-punctuated wording still compares.
    return "".join(ch for ch in text if ch.isalnum())


def similarity(a: str, b: str) -> float:
    """0..1 similarity of two entry bodies (metadata ignored)."""
    from difflib import SequenceMatcher

    left, right = _normalize(split_meta(a)[0]), _normalize(split_meta(b)[0])
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    # SequenceMatcher is quadratic; long entries are capped to keep writes cheap.
    return SequenceMatcher(None, left[:800], right[:800], autojunk=False).ratio()


def _differs_only_in_short_token(left: str, right: str) -> bool:
    """True when two different bodies differ by swapping an ASCII name-like token.

    ``server A runs nginx`` and ``server B runs nginx`` (or ``nginx`` -> ``apache``)
    score above any similarity threshold yet are two facts, not one reworded fact.
    A changed number (``10 秒`` -> ``20 秒``) is a correction and stays eligible for
    supersede.  A Chinese swap (``喜欢`` -> ``讨厌``, ``中文`` -> ``英文``) is a change
    of mind, not a different subject, so it is NOT skipped here.
    """
    from difflib import SequenceMatcher

    def _name_like(piece: str) -> bool:
        return bool(piece) and all(ch.isascii() and ch.isalnum() for ch in piece)

    matcher = SequenceMatcher(None, left, right, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "replace":
            continue
        old_piece, new_piece = left[i1:i2], right[j1:j2]
        if _name_like(old_piece) and _name_like(new_piece):
            if not (old_piece.isdigit() and new_piece.isdigit()):
                return True
    return False


def find_conflict(entries: Iterable[str], new_entry: str) -> Optional[dict[str, Any]]:
    """The entry a new one should replace, or None.

    ``kind`` decides the threshold: a same-kind rewrite at 0.78 is the same fact said
    differently, while cross-kind wording needs 0.88 before we assume it supersedes.
    Protected entries are never returned for automatic replacement; the caller gets
    ``blocked: True`` instead so it can ask the model to use an explicit replace.
    """
    new_kind = entry_kind(new_entry)
    new_body = split_meta(new_entry)[0]
    best: Optional[dict[str, Any]] = None
    for index, old in enumerate(entries):
        old_body = split_meta(old)[0]
        if not old_body or old_body == new_body:
            continue
        score = similarity(old_body, new_body)
        left, right = _normalize(old_body), _normalize(new_body)
        if left and right and _differs_only_in_short_token(left, right):
            continue
        # Containment only supersedes in one direction: the new entry may add detail to
        # the stored one (old in new). When the stored entry already covers the new,
        # narrower wording, there is nothing to replace — keep the fuller record.
        if len(left) >= 6 and len(right) >= 6:
            if right in left and right != left:
                continue
            if left in right:
                score = max(score, 0.9)
        same_kind = entry_kind(old) == new_kind
        protected = is_protected(old)
        # A near-copy of the settled core is refused earlier and louder: adding it
        # beside the original is how two versions of one rule start to coexist.
        threshold = 0.70 if protected else (0.78 if same_kind else 0.88)
        if score < threshold:
            continue
        if best is None or score > best["score"]:
            best = {"index": index, "entry": old, "score": score,
                    "same_kind": same_kind, "blocked": protected}
    return best


def covering_entry(entries: Iterable[str], new_entry: str) -> Optional[str]:
    """The stored entry that already contains this (narrower) fact, or ``None``.

    ``server A runs nginx on port 80`` covers ``server A runs nginx``: adding the
    shorter wording beside it would be a second copy of the same fact, so the caller
    keeps the fuller record and writes nothing.
    """
    new_body = split_meta(new_entry)[0]
    right = _normalize(new_body)
    if len(right) < 6:
        return None
    for old in entries:
        left = _normalize(split_meta(old)[0])
        if len(left) > len(right) and right in left:
            return old
    return None


# ---------------------------------------------------------------------------
# Archive
# ---------------------------------------------------------------------------

def _today() -> str:
    return date.today().isoformat()


def archive_path(memories_dir: Path, when: Optional[str] = None) -> Path:
    stamp = when or _today()
    return Path(memories_dir) / "archive" / f"{stamp[:7]}.md"


def archive_entry(memories_dir: Path, entry: str, *, reason: str,
                  superseded_by: str = "", when: Optional[str] = None) -> Optional[Path]:
    """Append one superseded/removed entry to ``memories/archive/YYYY-MM.md``.

    The file is plain Markdown and one entry per line, so a human can read or restore
    it.  Best-effort by design: a failure is logged, never allowed to veto the memory
    write that already succeeded.
    """
    body = (entry or "").strip()
    if not body:
        return None
    try:
        path = archive_path(memories_dir, when)
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = when or datetime.now().strftime("%Y-%m-%d %H:%M")
        flat = " ".join(body.split())
        note = f"archived={stamp} reason={reason}"
        if superseded_by:
            preview = " ".join(split_meta(superseded_by)[0].split())[:60]
            note += f" by={preview}"
        line = f"- {flat}  <!-- {note} -->\n"
        new_file = not path.exists() or path.stat().st_size == 0
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            if new_file:
                handle.write(f"# 记忆归档 {stamp[:7]}\n\n")
            handle.write(line)
        return path
    except Exception as exc:  # pragma: no cover - disk trouble only
        logger.warning("memory archive write failed: %s", exc)
        return None


def read_archive(memories_dir: Path) -> list[tuple[str, str]]:
    """``[(body, archived_note)]`` from every monthly archive file."""
    out: list[tuple[str, str]] = []
    folder = Path(memories_dir) / "archive"
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.md")):
        try:
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                stripped = line.strip()
                if not stripped.startswith("- "):
                    continue
                body = stripped[2:]
                note = ""
                match = re.search(r"<!--\s*archived=(?P<note>.*?)-->", body)
                if match:
                    note = match.group("note").strip()
                    body = body[: match.start()].strip()
                if body:
                    out.append((body, note))
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("memory archive read failed for %s: %s", path, exc)
    return out


_DEEP_TIME_WORDS = ("以前", "那天", "上次", "之前", "很久")
_DEEP_DATE_RE = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?")


def _deep_when(stem: str) -> str:
    """The date a compressed deep-sea file covers (``YYYY-MM-DD`` or ``YYYY-MM``)."""
    match = _DEEP_DATE_RE.search(stem or "")
    if not match:
        return ""
    year, month, day = match.group(1), match.group(2), match.group(3)
    return f"{year}-{month}-{day or '01'}"


def search_deep(memories_dir: Path, query: str, *, limit: int = 3,
                exclude: Iterable[str] = ()) -> list["Recalled"]:
    """Keyword scan over ``memories/archive/deep/*.gz`` — no index, no model call.

    The deep sea is the compressed tail of the archive: easy to forget, and worth
    dredging only when normal recall comes up empty and the person is asking about
    something old ("以前", "上次", …), or when the model explicitly searches history.
    A line must share enough of the query's tokens; results are labelled ``deep``.
    """
    if not query or not query.strip() or limit <= 0:
        return []
    folder = Path(memories_dir) / "archive" / "deep"
    if not folder.is_dir():
        return []
    tokens = set(query_tokens(query))
    if not tokens:
        return []
    index = MemoryIndex(Path(memories_dir))
    cutoff = index.forget_before()
    excluded = {split_meta(item)[0] for item in exclude if item}
    best: dict[str, Recalled] = {}
    for path in sorted(folder.glob("*.gz")):
        when = _deep_when(path.stem)
        if cutoff and when:
            if when[:10] <= cutoff or (when.endswith("-01") and when[:7] <= cutoff[:7]):
                continue
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as handle:
                lines = handle.readlines()
        except (OSError, EOFError) as exc:
            logger.debug("deep archive read failed for %s: %s", path, exc)
            continue
        for raw in lines:
            line = raw.strip()
            if not line.startswith("- "):
                continue
            body = re.sub(r"<!--.*?-->", "", line[2:]).strip()
            if not body or body in excluded:
                continue
            matches = len(tokens & set(search_tokens(body).split()))
            # Long queries share incidental bigrams ("无关的…" both sides); demand more
            # of them before calling a line a hit.
            needed = 3 if len(tokens) >= 8 else (2 if len(tokens) >= 2 else 1)
            if matches < needed:
                continue
            score = matches / len(tokens)
            existing = best.get(body)
            if existing is None or score > existing.score:
                best[body] = Recalled(body=body, target="deep", source="deep", status="deep",
                                      kind="fact", when=when, score=score)
    result = sorted(best.values(), key=lambda item: item.score, reverse=True)[:limit]
    if result:
        logger.info("[deep-dive] hits=%d query=%r", len(result), (query or "")[:60])
    else:
        logger.debug("[deep-dive] hits=0 query=%r", (query or "")[:60])
    return result


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[㐀-鿿]+")
_WORD_RE = re.compile(r"[a-z0-9_]+")


# Two-character pieces that carry no topic: question words, pronouns, fillers and
# the bigrams they straddle into ("是什", "什么"). Matching on them pulled in any
# memory that also said "我们"/"什么", so recall returned unrelated lines. They
# are dropped from the QUERY side only; stored text is indexed unchanged.
_QUERY_FILLER = frozenset("""
我们 你们 他们 她们 它们 咱们 自己 这个 那个 这些 那些 这里 那里 这样 那样 这么 那么
什么 怎么 怎样 为什 为何 哪个 哪些 哪里 多少 几个 是不 不是 是什 么样 是否 有没 没有
可以 能不 能否 一下 一点 一个 现在 刚才 还是 就是 然后 但是 所以 因为 如果 的话 而且
请你 帮我 给我 告诉 一样 知道 觉得 应该 需要 想要 我想 你说 我说 说过 记得 吗你 呢我
的吗 了吗 的呢 了吧 你的 我的 他的 是我 是你 有什 么的 么你 么我 啊我 吧我 问你 你是
""".split())


def query_tokens(text: str) -> list[str]:
    """Search tokens for a QUERY: :func:`search_tokens` minus topic-free pieces.

    Falls back to the full token list when every piece is filler, so a short
    question still searches on something.
    """
    tokens = search_tokens(text).split()
    content = [token for token in tokens if token not in _QUERY_FILLER]
    return content or tokens


def search_tokens(text: str) -> str:
    """Space-separated index tokens: latin words plus CJK bigrams.

    FTS5's unicode61 splits CJK poorly for phrase search; bigrams make a phrase
    like "发布账号" findable as "发布 布账 账号".
    """
    lowered = unicodedata.normalize("NFKC", text or "").lower()
    tokens = _WORD_RE.findall(lowered)
    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return " ".join(dict.fromkeys(tokens))


@dataclass
class Recalled:
    body: str
    target: str
    source: str
    status: str
    kind: str
    when: str
    score: float
    rowid: int = 0


class MemoryIndex:
    """Rebuildable FTS index over the memory files."""

    def __init__(self, memories_dir: Path):
        self.dir = Path(memories_dir)
        self.db_path = self.dir / "index.db"

    # -- connection / schema ------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS files(
                path TEXT PRIMARY KEY, mtime REAL NOT NULL, size INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS entries(
                rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT UNIQUE,
                target TEXT NOT NULL,
                source TEXT NOT NULL,
                body TEXT NOT NULL,
                meta TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'fact',
                ts TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                supersedes TEXT NOT NULL DEFAULT '',
                use_count INTEGER NOT NULL DEFAULT 0,
                last_used REAL NOT NULL DEFAULT 0,
                file TEXT NOT NULL DEFAULT '');
            CREATE INDEX IF NOT EXISTS entries_source ON entries(source);
            CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(body, tokens);
            """
        )

    # -- freshness ----------------------------------------------------------
    def _source_files(self) -> list[Path]:
        files: list[Path] = []
        # forget.json is not indexed, but a new reset marker must invalidate the cache.
        for name in ("MEMORY.md", "USER.md", "forget.json"):
            path = self.dir / name
            if path.exists():
                files.append(path)
        for sub in ("daily", "archive"):
            folder = self.dir / sub
            if folder.is_dir():
                files.extend(sorted(folder.glob("*.md")))
        return files

    def _fingerprint(self, files: list[Path]) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        for path in files:
            try:
                stat = path.stat()
                out[str(path)] = [stat.st_mtime, stat.st_size]
            except OSError:
                out[str(path)] = [0, 0]
        return out

    def is_stale(self) -> bool:
        if not self.db_path.exists():
            return True
        files = self._source_files()
        try:
            conn = self._connect()
            try:
                self._schema(conn)
                stored = {row["path"]: [row["mtime"], row["size"]] for row in conn.execute("SELECT * FROM files")}
                return stored != self._fingerprint(files)
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            return True

    def ensure(self, *, force: bool = False) -> bool:
        """Rebuild when the files changed (or on demand); False when the index failed."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with _dir_lock(self.dir):
                if not force and not self.is_stale():
                    return True
                self.rebuild()
            return True
        except Exception as exc:
            logger.warning("memory index unavailable (%s); recall will be empty until it rebuilds", exc)
            return False

    def _use_stats(self) -> dict[str, tuple[int, float]]:
        """``body -> (use_count, last_used)`` from the index about to be replaced.

        Use counts are learned behaviour, not derived from the files, so a rebuild
        must carry them across instead of resetting every entry to zero.
        """
        if not self.db_path.exists():
            return {}
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=1.0)
            try:
                rows = conn.execute(
                    "SELECT body, use_count, last_used FROM entries "
                    "WHERE use_count > 0 OR last_used > 0").fetchall()
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            return {}
        return {str(body): (int(count or 0), float(last or 0.0)) for body, count, last in rows}

    def rebuild(self) -> None:
        files = self._source_files()
        rows = self._collect(files)
        use_stats = self._use_stats()
        tmp = self.db_path.with_suffix(f".db.{os.getpid()}.{threading.get_ident()}.tmp")
        if tmp.exists():
            tmp.unlink()
        conn = sqlite3.connect(str(tmp), timeout=2.0)
        try:
            self._schema(conn)
            for row in rows:
                cursor = conn.execute(
                    "INSERT INTO entries(id,target,source,body,meta,kind,ts,status,supersedes,file) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (row["id"], row["target"], row["source"], row["body"], row["meta"],
                     row["kind"], row["ts"], row["status"], row["supersedes"], row["file"]),
                )
                conn.execute("INSERT INTO fts(rowid,body,tokens) VALUES(?,?,?)",
                             (cursor.lastrowid, row["body"], search_tokens(row["body"])))
            for body, (use_count, last_used) in use_stats.items():
                conn.execute("UPDATE entries SET use_count=?, last_used=? WHERE body=?",
                             (use_count, last_used, body))
            for path, (mtime, size) in self._fingerprint(files).items():
                conn.execute("INSERT OR REPLACE INTO files(path,mtime,size) VALUES(?,?,?)",
                             (path, mtime, size))
            conn.commit()
        finally:
            conn.close()
        os.replace(tmp, self.db_path)

    def forget_before(self) -> str:
        """The reset marker's cutoff (``YYYY-MM-DD``), or ``""`` when the profile never reset."""
        path = self.dir / "forget.json"
        if not path.is_file():
            return ""
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError):
            return ""
        value = str(payload.get("forget_before") or "") if isinstance(payload, dict) else ""
        return value[:10] if len(value) >= 10 else ""

    def _collect(self, files: list[Path]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        cutoff = self.forget_before()

        def add(target: str, source: str, body: str, *, kind: str = "", ts: str = "",
                status: str = "active", supersedes: str = "", file: str = "") -> None:
            body = body.strip()
            if not body:
                return
            # A reset hides daily notes up to the reset day. Active project memory and
            # the new USER.md seed carry no cutoff and stay.
            if cutoff and source == "daily" and ts[:10] and ts[:10] <= cutoff:
                return
            digest = hashlib.sha1(f"{target}|{source}|{body}".encode("utf-8")).hexdigest()[:16]
            if digest in seen:
                return
            seen.add(digest)
            meta = split_meta(body)[1]
            rows.append({
                "id": digest, "target": target, "source": source, "body": body,
                "meta": json.dumps(meta, ensure_ascii=False),
                "kind": kind or meta.get("kind", "fact").lower(),
                "ts": ts or meta.get("t", ""), "status": status,
                "supersedes": supersedes or meta.get("supersedes", ""), "file": file,
            })

        memory = self.dir / "MEMORY.md"
        if memory.exists():
            for entry in _read_entries(memory):
                add("memory", "memory", entry, file=str(memory))
        user = self.dir / "USER.md"
        if user.exists():
            for entry in _read_entries(user):
                add("user", "user", entry, file=str(user))
        daily = self.dir / "daily"
        if daily.is_dir():
            for path in sorted(daily.glob("*.md")):
                try:
                    text = path.read_text(encoding="utf-8-sig").strip()
                except (OSError, UnicodeDecodeError):
                    continue
                add("memory", "daily", text, ts=path.stem, file=str(path))
        for body, note in read_archive(self.dir):
            ts = ""
            if note:
                # read_archive already strips "archived="; the note starts with the date.
                match = re.search(r"(\d{4}-\d{2}-\d{2})", note)
                ts = match.group(1) if match else ""
            # Entries the reset archived are forgotten regardless of their archive date.
            if "reason=forgot-user" in (note or ""):
                continue
            if cutoff and ts[:10] and ts[:10] < cutoff:
                continue
            add("memory", "archive", body, status="superseded", ts=ts,
                file=str(archive_path(self.dir, ts or None)))
        return rows

    # -- recall -------------------------------------------------------------
    def recall(self, query: str, *, exclude: Iterable[str] = (), limit: int = 3,
               budget_chars: int = 1600) -> list[Recalled]:
        if not query or not query.strip():
            return []
        if not self.ensure():
            return []
        excluded = {split_meta(item)[0] for item in exclude if item}
        tokens = query_tokens(query)
        try:
            conn = self._connect()
            try:
                rows = self._query(conn, query, tokens)
            finally:
                conn.close()
        except sqlite3.DatabaseError as exc:
            logger.warning("memory index query failed (%s); rebuilding once", exc)
            try:
                self.rebuild()
                conn = self._connect()
                try:
                    rows = self._query(conn, query, tokens)
                finally:
                    conn.close()
            except Exception:
                return []

        from .main_agent import is_zero

        zero = is_zero(self.dir.parent)
        scored: list[Recalled] = []
        activity_hits = entity_hits = emotion_hits = 0
        dropped = 0
        now = time.time()
        for row in rows:
            body = row["body"]
            # The prompt snapshot already carries active entries. Archived wording is
            # still worth surfacing (labelled obsolete), so it skips the exclusion.
            if row["source"] != "archive" and split_meta(body)[0] in excluded:
                continue
            kind = row["kind"] or "fact"
            score = float(row["rank"] or 0.0)
            score *= _KIND_WEIGHT.get(kind, 1.0)
            if row["source"] == "archive":
                score *= 0.55
            elif row["source"] == "daily":
                score *= 1.08
            score += math.log1p(row["use_count"] or 0) * 0.05
            # Active latent layer: recently used entries stay warm (3-day half-life),
            # names/places/events in this message wake their entries, strong emotion sticks.
            last_used = row["last_used"] if "last_used" in row.keys() else None
            if last_used:
                age_days = max(0.0, (now - float(last_used)) / 86400.0)
                activity = 0.25 * 0.5 ** (age_days / _ACTIVITY_HALF_LIFE_DAYS)
                if activity > 0.02:
                    score += activity
                    activity_hits += 1
            # Tokens are lowercased (NFKC); compare against the same folding of the body,
            # or an English word like "dryRun" never counts as a hit.
            folded = unicodedata.normalize("NFKC", body).lower()
            matched = sum(1 for token in tokens if len(token) >= 2 and token in folded)
            # Relevance floor: a line must share enough of the question's CONTENT
            # pieces. BM25 always returns its best rows, relevant or not; injecting
            # them costs tokens and pulls the model off topic.
            content = [token for token in tokens if len(token) >= 2]
            if content:
                # Chinese bigrams straddle word boundaries ("目那", "个接"), so a
                # question's real topic words are about a quarter of its pieces.
                needed = min(3, max(1, math.ceil(len(content) / 4)))
                if matched < needed and not (row["source"] == "daily" and matched >= 1):
                    dropped += 1
                    continue
            if matched:
                score += 0.5 * min(matched, 2)
                entity_hits += 1
            emotion = _emotion_strength(body)
            if zero and emotion >= 0.5:
                score *= 1.2
                emotion_hits += 1
            scored.append(Recalled(
                body=split_meta(body)[0], target=row["target"], source=row["source"],
                status=row["status"], kind=kind, when=row["ts"], score=score, rowid=row["rowid"]))
        scored.sort(key=lambda item: item.score, reverse=True)
        if activity_hits or entity_hits or emotion_hits:
            logger.info("[recall-boost] rows=%d activity=%d entity=%d emotion=%d",
                        len(scored), activity_hits, entity_hits, emotion_hits)

        picked: list[Recalled] = []
        used = 0
        for item in scored:
            if len(picked) >= limit:
                break
            if used + len(item.body) > budget_chars and picked:
                break
            picked.append(item)
            used += len(item.body)
        logger.info("[recall] query=%r tokens=%d candidates=%d dropped_low=%d picked=%d chars=%d",
                    (query or "")[:40], len(tokens), len(rows), dropped, len(picked), used)
        return picked

    @staticmethod
    def _query(conn: sqlite3.Connection, query: str, tokens: list[str]) -> list[sqlite3.Row]:
        base = ("SELECT e.rowid, e.body, e.target, e.source, e.status, e.kind, e.ts, e.use_count, "
                "e.last_used, (-bm25(fts)) AS rank FROM fts JOIN entries e ON e.rowid = fts.rowid ")
        if tokens:
            match = " OR ".join(f'"{token}"' for token in tokens)
            sql = base + "WHERE fts MATCH ? ORDER BY rank DESC LIMIT 40"
            return list(conn.execute(sql, (match,)))
        like = f"%{query.strip()}%"
        sql = base + "WHERE e.body LIKE ? ORDER BY rank DESC LIMIT 40"
        return list(conn.execute(sql, (like,)))

    def record_use(self, rowids: Iterable[int]) -> None:
        ids = [int(x) for x in rowids if x]
        if not ids:
            return
        try:
            conn = self._connect()
            try:
                conn.executemany("UPDATE entries SET use_count = use_count + 1, last_used = ? WHERE rowid = ?",
                                 [(time.time(), rowid) for rowid in ids])
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:  # pragma: no cover
            logger.debug("memory index use-count update failed: %s", exc)


def _read_entries(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    return [part.strip() for part in text.split("§") if part.strip()]


__all__ = [
    "ENTRY_DELIMITER", "MemoryIndex", "Recalled", "archive_entry", "archive_path",
    "covering_entry", "entry_kind", "entry_weight", "find_conflict", "is_protected", "read_archive",
    "search_deep", "search_tokens", "similarity", "split_meta",
]
