"""MemoryStore — bounded, file-backed curated memory (MEMORY.md / USER.md).
Entries are joined by ``ENTRY_DELIMITER``; budgets are in chars (model-independent).
Module state that tests monkeypatch (``get_memory_dir``, ``fcntl``/``msvcrt``) stays
in ``tools.memory_tool`` and is read lazily."""

import logging
import os
import re
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils import atomic_write_text
from approval.threat_patterns import first_threat_message as _first_threat_message

logger = logging.getLogger("tools.memory_tool")

# Block header prefixes rendered by _render_block; agent/conversation_compression.py
# matches them to detect a leftover block for an emptied target — keep in lockstep.
MEMORY_BLOCK_HEADERS = {
    "memory": "MEMORY (your personal notes)", "user": "USER PROFILE (who the user is)"}

ENTRY_DELIMITER = "\n§\n"


def _redact_for_store(text: str) -> str:
    """Keep this profile's .env secrets out of long-term memory, even opaque ones."""
    try:
        from agent.redact import redact_for_persistence

        return redact_for_persistence(text)
    except Exception:
        return text


def _scan_memory_content(content: str) -> Optional[str]:
    """Error string if *content* matches injection/exfil patterns. Strict scope:
    memory enters the system prompt, so a poisoned entry persists across sessions."""
    return _first_threat_message(content, scope="strict")


# Why the last refusal/failure in this context happened, for the shared metric only (a closed name from
# shared_metrics_contract.MEMORY_OP_FAILURE_CLASSES); never part of the result the model sees.
FAILURE_CLASS: ContextVar[str] = ContextVar("memory_failure_class", default="other")
_BACKUP_FAILED = " (BACKUP FAILED — file unchanged on disk)"


def _error(message: str, failure_class: str, **extra) -> dict[str, Any]:
    FAILURE_CLASS.set(failure_class)
    return {"success": False, "error": message, **extra}


def _store_target(filename: str) -> str:
    """The memory tool target that owns a store file, for hints that show the call to make."""
    return "user" if filename == "USER.md" else "memory"


_DECISION_WORDS = ("以后", "记住", "规定", "决定", "拍板", "定了", "定下")
_PREFERENCE_WORDS = ("喜欢", "讨厌", "偏好")
_CORRECTION_WORDS = ("不对", "错了", "改成")
_PROMISE_WORDS = ("答应", "承诺", "保证", "说好", "约定", "promise")
_RELATIONSHIP_WORDS = ("伙伴", "信任", "关系", "相处", "感情")
_SHARED_WORDS = ("一起", "那次", "我们俩", "共同", "第一次")

# Kinds that hold what is between the person and the agent; the prompt shows them first.
BOND_KINDS = ("promise", "decision", "relationship", "shared")
BOND_KIND_LABELS = {"promise": "承诺", "decision": "决定", "relationship": "关系", "shared": "共同经历"}
OPEN_SECTION_INTRO = (
    "还没做完的事（不管在哪个对话里开始的，都还算数）：主人回来只说一句“验证”“继续”“好了”，多半就是指这里。"
    "先接着这里办；办完了，或者主人说不用了，就用 memory 把那一条删掉，不然下次还会当成没做完。\n")


def _infer_entry_kind(text: str) -> str:
    """The small kind vocabulary the memory files already carry, guessed from wording.
    The model can name the kind itself (``kind`` on a memory operation); this is the fallback."""
    if any(word in text for word in _CORRECTION_WORDS):
        return "correction"
    if any(word in text for word in _PROMISE_WORDS):
        return "promise"
    if any(word in text for word in _PREFERENCE_WORDS):
        return "preference"
    if any(word in text for word in _DECISION_WORDS):
        return "decision"
    if any(word in text for word in _RELATIONSHIP_WORDS):
        return "relationship"
    if any(word in text for word in _SHARED_WORDS):
        return "shared"
    return "fact"


def _annotate_entry(body: str, target: str, meta: Optional[dict[str, str]] = None,
                    previous: str = "") -> str:
    """``body`` with the ``<!-- mem ... -->`` comment the write path keeps beside it.

    The store hands out clean entry text; the comment is re-attached on every write so
    ``scope=user`` survives for the reset path, and the kind/t it already had are kept
    rather than reset on each edit.
    """
    from datetime import date

    prior = meta or {}
    previous_pairs: dict[str, str] = {}
    if previous and "<!-- mem" in previous:
        with suppress(Exception):
            from agent.memory_index import split_meta

            previous_pairs = split_meta(previous)[1]
    kind = prior.get("kind") or previous_pairs.get("kind") or _infer_entry_kind(body)
    stamp = prior.get("t") or previous_pairs.get("t") or date.today().isoformat()
    scope = prior.get("scope") or previous_pairs.get("scope") or (
        "user" if target == "user" else "project")
    pairs = {"kind": kind, "t": stamp, "scope": scope}
    for key, value in {**previous_pairs, **prior}.items():
        if key not in pairs and value:
            pairs[key] = value
    return body + " <!-- mem " + " ".join(f"{key}={value}" for key, value in pairs.items()) + " -->"


def _drift_error(path: Path, bak_path: str) -> dict[str, Any]:
    """External drift: the file wouldn't round-trip, so flushing would discard content."""
    return _error((
        f"Refusing to write {path.name}: it holds an entry larger than the whole store's char limit, "
        f"i.e. free-form text written without § delimiters (the patch tool, a shell append, a manual "
        f"edit). Rewriting it would lose that text. A snapshot was saved to {bak_path}. Resolve the drift first — "
        f"either rewrite the file as a clean §-delimited list of entries, or move the extra "
        f"content out — then retry. This guard exists to prevent silent data loss (issue #26045)."
    ), "drift", drift_backup=bak_path, remediation=(
        "Open the .bak file, integrate the missing entries into the memory tool with one add op per entry via "
        f"memory(target='{_store_target(path.name)}', operations=[{{action: 'add', content: ...}}]), then remove or "
        "rewrite the original file to a clean state."))


def _read_failed_error(path: Path) -> dict[str, Any]:
    """Existing-but-unreadable file: saving from an assumed-empty view would wipe it."""
    return _error(
        f"Refusing to write {path.name}: the file exists on disk but could not be read right now "
        f"(temporarily locked by another program, a permission change, invalid/corrupt text encoding, "
        f"or a filesystem error). Treating an unreadable file as empty and saving would wipe existing "
        f"memory, so the write is refused. Nothing was changed — retry in a moment.", "read_failed")


# Typography a model re-types differently from the stored entry: every quote/backtick -> "'",
# every dash/minus -> "-". Plus whitespace runs (re-wrapped lines, NBSP) -> one space.
_MATCH_FOLD = str.maketrans({**dict.fromkeys("\"`\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f", "'"),
                             **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")})


def _normalize_for_match(text: str) -> str:
    """Quote/dash/whitespace-folded form for tolerant old_text matching. Models re-emit an
    entry with straight quotes for curly ones, '-' for an em dash, unwrapped lines, or a
    newline over-escaped to a literal backslash-n, and a byte-exact substring test then
    reports "No entry matched" for an unambiguous target."""
    return " ".join(str(text).replace("\\n", " ").translate(_MATCH_FOLD).split())


def _substring_matches(entries: list[str], old_text: str) -> list[int]:
    """Indices of entries containing *old_text*: byte-exact first, else typography-folded."""
    if exact := [i for i, e in enumerate(entries) if old_text in e]:
        return exact
    needle = _normalize_for_match(old_text)
    if not any(c.isalnum() for c in needle):  # punctuation/space alone would select a whole entry
        return []
    return [i for i, e in enumerate(entries) if needle in _normalize_for_match(e)]


def _find_unique_match(entries: list[str], old_text: str) -> tuple[Optional[int], bool]:
    """``(index, ambiguous)`` for entries matching *old_text*. A whole-entry
    EXACT match (``old_text == entry``) takes absolute priority — substring
    matches are only considered when no entry equals *old_text*, so a short
    entry stays addressable even when its full text is contained inside a
    longer sibling entry (remove('test') vs '...tests pass...'). Exact-duplicate
    matches are safe (first wins); distinct matches → ``(None, True)``."""
    exact = [i for i, e in enumerate(entries) if e == old_text]
    matches = exact or _substring_matches(entries, old_text)
    if len({entries[i] for i in matches}) > 1:
        return None, True
    return (matches[0] if matches else None), False


def _no_match_error(entries: list[str], old_text: str, verb: str, **extra) -> dict[str, Any]:
    """Zero-match error that names the fix: the entries sharing the most words with
    *old_text* (a paraphrased or stale old_text usually still shares most of them), and a
    pointer when old_text spans several entries joined by the delimiter."""
    def _words(text: str) -> set:
        return set(re.findall(r"\w+", text.lower()))
    words = _words(old_text)
    scored = sorted(((len(words & _words(e)) / len(words), i) for i, e in enumerate(entries)) if words else [],
                    key=lambda p: (-p[0], p[1]))
    closest = [entries[i] for score, i in scored[:3] if score >= 0.3]
    hint = (" old_text must come from ONE entry ('§' separates entries); use one op per entry."
            if "§" in old_text else "")
    return _error(f"No entry matched '{old_text}'.{hint} Retry the {verb} with old_text copied verbatim "
                  f"from the intended entry" + (" (closest_entries below)." if closest else "."), "no_match",
                  **({"closest_entries": closest} if closest else {}), **extra)


def _over_limit(new_total: int, limit: int) -> str:
    return f"would put memory at {new_total:,}/{limit:,} chars: free at least {new_total - limit:,} chars"


# Patch content cannot be empty, and 'remove' would drop the sibling facts in the entry.
PATCH_DROP_HINT = "To drop text inside an entry, patch a longer span that contains it; 'remove' deletes the whole entry."


def _repeated_span_message(old_text: str, count: int) -> str:
    return (f"'{old_text}' appears {count} times in the matched entry, and patch edits one span. "
            f"Include more surrounding text so old_text occurs once.")


def _span_occurrences(text: str, span: str) -> int:
    """Occurrences of *span* in *text*, overlapping ones included: '00' occurs twice in '1000'."""
    return sum(text.startswith(span, i) for i in range(len(text) - len(span) + 1))


def _patch_entry(entry: str, old_text: str, new_text: str) -> tuple[Optional[str], str, str]:
    """``(patched entry, "", "none")``, or ``(None, error, failure class)`` when the span occurs more
    than once in the entry, the edit changes nothing, or the patched entry fails the threat scan.
    Single and batch patches both go through here, so they share one rule."""
    if (count := _span_occurrences(entry, old_text)) > 1:
        return None, _repeated_span_message(old_text, count), "ambiguous"
    patched = entry.replace(old_text, new_text, 1)
    if patched == entry:
        return None, f"Patch is a no-op: '{old_text}' -> '{new_text}' leaves the entry unchanged.", "invalid_args"
    if scan_error := _scan_memory_content(patched):
        return None, scan_error, "scan_blocked"
    return patched, "", "none"


def _pinned_index(entries: list[str], matched_entry: str) -> Optional[int]:
    """Index of the exact entry a staged write was reviewed against; None once it is gone (stale)."""
    return entries.index(matched_entry) if matched_entry in entries else None


def _stale_entry_message(entry: str) -> str:
    return (f"Entry changed since it was staged, so this write was not applied: '{entry}' is no longer "
            f"in memory as reviewed. Recreate the change against the current entry or reject it; the "
            f"pending record has been preserved.")


# Optional third value of an _apply closure: a dict merged into the success payload —
# e.g. the full text an entry-level replace overwrote, so a whole-entry write is never
# silent about the loss (#117952). Same convention as _error(**extra).


class MemoryStore:
    """Bounded curated memory with file persistence; one instance per AIAgent.
    ``_system_prompt_snapshot`` is frozen at load time (prefix-cache stable);
    ``memory_entries`` / ``user_entries`` are live state persisted to disk."""

    # Failed consolidation attempts (overflow / zero-match) allowed per turn before
    # a TERMINAL "save skipped" result, so a fragile replace/add can't loop the turn
    # to budget exhaustion and suppress the user's reply.
    # See #42405.
    _MAX_CONSOLIDATION_FAILURES_PER_TURN = 3

    def __init__(self, memory_char_limit: int = 2200, user_char_limit: int = 1375, *,
                 memory_enabled: bool = True, user_profile_enabled: bool = True):
        self.memory_entries: list[str] = []
        self.user_entries: list[str] = []
        self.memory_char_limit, self.user_char_limit = memory_char_limit, user_char_limit
        self.memory_enabled, self.user_profile_enabled = memory_enabled, user_profile_enabled
        self._system_prompt_snapshot: dict[str, str] = {"memory": "", "user": ""}
        # Entry bodies frozen into the prompt at load; per-turn recall only adds what is NOT
        # here (mid-session writes, daily notes, archived old wording).
        self._snapshot_entries: dict[str, set[str]] = {"memory": set(), "user": set()}
        # Bodies already injected by per-turn recall in THIS session: repeating them every
        # turn only burns context, so they join the exclusion set after their first turn.
        self._recalled_bodies: set[str] = set()
        # body -> its full annotated line, so metadata (kind/t/scope) survives a rewrite
        # while the entries this store exposes stay plain text.
        self._meta_by_body: dict[str, str] = {}
        self._consolidation_failures = 0  # per turn; reset by reset_consolidation_failures()

    # Per-turn counter of failed at-capacity consolidation attempts; reset at each turn boundary by
    # reset_consolidation_failures() (#42405).
    def target_enabled(self, target: str) -> bool:
        return self.user_profile_enabled if target == "user" else self.memory_enabled

    def reset_consolidation_failures(self) -> None:
        """Call at turn start."""
        self._consolidation_failures = 0

    def _consolidation_failure(self, response: dict[str, Any]) -> dict[str, Any]:
        """Count a consolidation failure: under the per-turn cap return ``response``
        (it says how to retry); past it a TERMINAL result so the model stops looping.

        Once the cap is exceeded, drop the retry instruction and return a TERMINAL result so the model stops
        looping memory calls and proceeds to answer the user — a failed memory side effect must never block
        the turn's reply (#42405).
        """
        self._consolidation_failures += 1
        if self._consolidation_failures <= self._MAX_CONSOLIDATION_FAILURES_PER_TURN:
            return response
        FAILURE_CLASS.set("retry_cap")
        return {"success": False, "done": True, "error": (
            f"Memory consolidation failed {self._consolidation_failures} times this turn. Stop retrying "
            "memory calls — leave memory unchanged for now and continue with your reply to the user. "
            "The fact can be saved in a later turn.")}

    def load_from_disk(self):
        """Load MEMORY.md / USER.md and capture the frozen system-prompt snapshot.
        Threat hits are replaced by a ``[BLOCKED: …]`` placeholder in the SNAPSHOT only;
        live lists keep the raw text so the user can see and remove poisoned entries
        (dropping them silently would hide the attack)."""
        from approval.threat_patterns import scan_for_threats
        from tools.context import host_feature_enabled
        if not host_feature_enabled("builtin_memory"):
            return  # hosted: this profile's MEMORY.md/USER.md are never the agent's

        def _sanitize(entry, filename):
            # Strict scope, same as writes; empty / already-blocked entries pass through.
            findings = scan_for_threats(entry, scope="strict") if entry and not entry.startswith("[BLOCKED:") else None
            if not findings:
                return entry
            logger.warning("Memory entry from %s blocked at load time: %s", filename, ", ".join(findings))
            return (f"[BLOCKED: {filename} entry contained threat pattern(s): {', '.join(findings)}. "
                    f"Removed from system prompt; use memory(action=remove, target='{_store_target(filename)}') "
                    f"to delete the original.]")

        if self._is_shared_target("user"):
            with suppress(Exception):
                self._migrate_local_user()

        for target in ("memory", "user"):
            path = self._path_for(target)
            from hermes_constants import mkdir_under_hermes_home

            mkdir_under_hermes_home(path.parent)
            # Deduplicate (order-preserving, first occurrence wins).
            entries = list(dict.fromkeys(
                self._entries_at(target, path, self._read_raw_checked(path)[0])))
            self._set_entries(target, entries)
            # External writers (MCP bridges, hand edits) can exceed the cap; the limit only fires on
            # add/replace, so the oversized block would silently ride in the prompt while every later
            # add is refused with no visible cause (#10877). Warn; never truncate a user's memories.
            if (count := self._char_count(target)) > (limit := self._char_limit(target)):
                logger.warning("%s exceeds its char limit on load: %d/%d chars. Entries stay loaded; "
                               "further additions are blocked until it is back under the limit.",
                               path.name, count, limit)
            self._system_prompt_snapshot[target] = self._render_block(target, [_sanitize(e, path.name) for e in entries])
            self._snapshot_entries[target] = set(entries)

        # File-first index: rebuild happens here (and after every write), so hand edits are
        # absorbed on the next load and a deleted index.db is recreated without data loss.
        with suppress(Exception):
            from agent.memory_index import MemoryIndex

            MemoryIndex(self._path_for("memory").parent).ensure()

    def search_memories(self, query: str, *, limit: int = 6, budget_chars: int = 2400) -> dict[str, Any]:
        """Active dredge: the model searches its own memory with words it chose.

        Automatic recall only sees the person's literal wording, so a memory phrased
        differently ("返回格式" vs "包一层 code data msg") is missed. Here the model
        rephrases the ask into the words the memory would use. Searches the active
        files, daily notes, superseded wording and the deep sea in one pass; lines
        already in the prompt snapshot are skipped. Read-only.
        """
        from agent.memory_index import MemoryIndex, search_deep

        index = MemoryIndex(self._path_for("memory").parent)
        exclude = self._snapshot_entries["memory"] | self._snapshot_entries["user"]
        hits = index.recall(query, exclude=exclude, limit=limit, budget_chars=budget_chars)
        deep = search_deep(index.dir, query, limit=max(1, limit // 2), exclude=exclude)
        if hits:
            index.record_use(hit.rowid for hit in hits)
        results = [{"layer": ("当日记事" if h.source == "daily" else
                                                   ("已过时" if h.status == "superseded" or h.source == "archive" else
                                                    ("用户" if h.target == "user" else "记忆"))),
                    "kind": h.kind, "when": (h.when or "")[:10], "text": h.body} for h in hits]
        results += [{"layer": "深海", "kind": h.kind, "when": (h.when or "")[:10], "text": h.body} for h in deep]
        logger.info("[memory-search] query=%r hits=%d deep=%d", (query or "")[:60], len(hits), len(deep))
        return {"success": True, "query": query, "count": len(results), "results": results,
                "note": ("Nothing found. Try other words the memory would use, or say you do not remember."
                         if not results else "Use only what answers the ask; do not recite the rest.")}

    def recall_context(self, query: str, *, limit: int = 3, budget_chars: int = 1600) -> str:
        """Per-turn recalled memory not already frozen into the prompt.

        Includes mid-session writes, ``memories/daily`` notes and relevant superseded
        wording from ``memories/archive`` (the old line is labelled obsolete). The
        frozen MEMORY/USER snapshot is excluded so recall never repeats the prompt.
        """
        if not query or not query.strip():
            return ""
        hits = []
        deep = []
        try:
            from agent.memory_index import MemoryIndex

            index = MemoryIndex(self._path_for("memory").parent)
            exclude = (self._snapshot_entries["memory"] | self._snapshot_entries["user"]
                       | self._recalled_bodies)
            hits = index.recall(query, exclude=exclude, limit=limit, budget_chars=budget_chars)
            if not hits:
                # Nothing in the active files: if the ask points at something old, dredge
                # the compressed deep sea. Its lines are labelled and never re-indexed.
                from agent.memory_index import _DEEP_TIME_WORDS, search_deep

                if any(word in query for word in _DEEP_TIME_WORDS):
                    deep = search_deep(index.dir, query, limit=limit, exclude=exclude)
            if hits:
                self._recalled_bodies.update(hit.body for hit in hits)
                index.record_use(hit.rowid for hit in hits)
        except Exception as exc:  # recall must never block a turn
            logger.debug("builtin memory recall failed: %s", exc)
        now_line = self._now_line(query, recall_hits=len(hits) + len(deep))
        if not hits:
            if deep:
                lines = [f"- [深海{(' · ' + hit.when[:10]) if hit.when else ''}] {hit.body}"
                         for hit in deep]
                return "\n".join(part for part in (now_line, *lines) if part)
            return now_line
        labels = {"user": "用户", "memory": "记忆"}
        lines = []
        for hit in hits:
            where = "当日记事" if hit.source == "daily" else ("已过时" if hit.status == "superseded" or hit.source == "archive" else labels.get(hit.target, "记忆"))
            when = f" · {hit.when[:10]}" if hit.when else ""
            kind = BOND_KIND_LABELS.get(hit.kind, hit.kind)
            lines.append(f"- [{where} · {kind}{when}] {hit.body}")
        return "\n".join(part for part in (now_line, "\n".join(lines)) if part)

    def _now_line(self, query: str, *, recall_hits: int = 0) -> str:
        """The 现在 line: what is being handled + current mood + what the heart-light lit."""
        try:
            from agent import heart_light, mood
            from agent.internal_prompts import is_internal
            from agent.zero_only import is_zero

            home = self._path_for("memory").parent.parent
            if not is_zero(home):
                return ""
            heart_light.update(home, query=query, recall_hits=recall_hits)
            # Internal prompts (background review, heartbeats) are not something the master
            # said, so they never become the "正在处理" line.
            doing = "" if is_internal(query) else " ".join((query or "").split())[:28]
            parts = [f"现在：正在处理「{doing}」"] if doing else []
            mood_text = mood.describe(home, session_key=self._session_key())
            if mood_text:
                parts.append(mood_text[:75])
            light = heart_light.describe(home)
            if light:
                parts.append(light[:85])
            line = "；".join(parts)
            if len(line) > 220:
                line = line[:218] + "…"
            logger.info("[now-line] %s", line)
            return line
        except Exception:
            logger.debug("now line skipped", exc_info=True)
            return ""

    @staticmethod
    @contextmanager
    def _file_lock(path: Path):
        """Exclusive lock on a separate .lock file so the memory file itself can
        still be atomically replaced."""
        from tools import memory_tool as _mt  # fcntl/msvcrt live (and are patched) there
        fcntl, msvcrt = _mt.fcntl, _mt.msvcrt
        lock_path = path.with_suffix(path.suffix + ".lock")
        from hermes_constants import mkdir_under_hermes_home

        mkdir_under_hermes_home(lock_path.parent)
        if fcntl is None and msvcrt is None:
            yield
            return
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        raw_fd = os.open(lock_path, flags, 0o600)
        try:
            # The creation mode is filtered through the process umask and does
            # not repair a lock left loose by an older Hermes process. Tighten
            # the opened inode before acquiring the lock so both cases are
            # owner-only. Operating on the fd avoids a path-swap window.
            if hasattr(os, "fchmod"):
                os.fchmod(raw_fd, 0o600)
            fd = os.fdopen(raw_fd, "r+", encoding="utf-8")
        except Exception:
            os.close(raw_fd)
            raise
        with fd:
            def _flock(unlock: bool):
                if fcntl:
                    fcntl.flock(fd, fcntl.LOCK_UN if unlock else fcntl.LOCK_EX)
                elif msvcrt is not None:
                    fd.seek(0)
                    locking = getattr(msvcrt, "locking", None)
                    if callable(locking):
                        mode = getattr(msvcrt, "LK_UNLCK" if unlock else "LK_LOCK", 0)
                        locking(fd.fileno(), mode, 1)
            _flock(False)
            try:
                yield
            finally:
                with suppress(OSError):
                    _flock(True)

    def _session_key(self) -> str:
        """The current session's key for per-session mood context (best effort)."""
        try:
            from hermes_constants import get_hermes_home

            home = Path(get_hermes_home())
            state = home / "state.db"
            if not state.is_file():
                return ""
            import sqlite3

            with suppress(Exception):
                connection = sqlite3.connect(state)
                try:
                    row = connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%session%' LIMIT 1"
                    ).fetchone()
                    if row:
                        columns = [item[1] for item in connection.execute(f"PRAGMA table_info({row[0]})")]
                        id_col = next((c for c in columns if c.endswith("id")), None)
                        if id_col:
                            value = connection.execute(
                                f"SELECT {id_col} FROM {row[0]} ORDER BY rowid DESC LIMIT 1"
                            ).fetchone()
                            if value and value[0]:
                                return str(value[0])
                finally:
                    connection.close()
        except Exception:
            pass
        return ""

    @staticmethod
    def _shared_user_path() -> Optional[Path]:
        """The installation-wide ``shared/USER.md`` when the shared layer exists.

        The shared profile is the one and only copy of who the owner is; bots write
        it through this store instead of keeping a local USER.md beside it.
        """
        try:
            from hermes_constants import get_default_hermes_root

            shared = get_default_hermes_root() / "shared"
            return shared / "USER.md" if shared.is_dir() else None
        except Exception:
            return None

    @classmethod
    def _path_for(cls, target: str) -> Path:
        from tools import memory_tool  # get_memory_dir is monkeypatched there
        if target == "user":
            shared = cls._shared_user_path()
            if shared is not None:
                return shared
        return memory_tool.get_memory_dir() / ("USER.md" if target == "user" else "MEMORY.md")

    @classmethod
    def _is_shared_path(cls, path: Path) -> bool:
        shared = cls._shared_user_path()
        if shared is None:
            return False
        try:
            return os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(shared))
        except Exception:
            return False

    @classmethod
    def _is_shared_target(cls, target: str) -> bool:
        return target == "user" and cls._shared_user_path() is not None

    def _decorate_shared_entry(self, content: str) -> str:
        """``date · actor：fact`` — the marker reset uses to forget only its own rows."""
        from agent.shared_memory import profile_entry_actor, shared_actor_label
        from tools import memory_tool

        text = (content or "").strip()
        if not text or profile_entry_actor(text):
            return text
        day = time.strftime("%Y-%m-%d")
        actor = shared_actor_label(Path(memory_tool.get_memory_dir()).parent)
        return f"{day} · {actor}：{text}"

    def _entries_at(self, target: str, path: Path, raw: str) -> list[str]:
        if target == "user" and self._is_shared_path(path):
            from agent.shared_memory import profile_entries

            return profile_entries(raw)
        return self._parse_entries(raw)

    def _migrate_local_user(self) -> None:
        """One-time move of a legacy local USER.md into the shared profile, then clear it.

        Older installs kept each bot's observations beside its own memories; now the
        shared file is the single copy. Safe to run on every load: an empty local file
        (or one only holding the first-meet placeholder) is a no-op.
        """
        from agent.shared_memory import (
            profile_entries, profile_entry_body, write_profile_entries)
        from agent.memory_index import split_meta
        from tools import memory_tool

        local = memory_tool.get_memory_dir() / "USER.md"
        shared = self._shared_user_path()
        if shared is None or not local.is_file() or self._is_shared_path(local):
            return
        raw, read_ok = self._read_raw_checked(local)
        if not read_ok:
            return
        entries: list[str] = []
        for entry in self._parse_entries(raw):
            try:
                body = split_meta(entry)[0]
            except Exception:
                body = entry
            if len(body.strip()) < 4 or "我还不知道你是谁" in body:
                continue
            entries.append(body.strip())
        if not entries:
            return
        with self._file_lock(shared):
            current_raw, shared_ok = self._read_raw_checked(shared)
            if not shared_ok:
                return
            current = profile_entries(current_raw)
            known = {profile_entry_body(entry) for entry in current}
            added = [self._decorate_shared_entry(entry) for entry in entries
                     if profile_entry_body(entry) not in known]
            if added:
                atomic_write_text(shared, write_profile_entries(current_raw, current + added),
                                  tmp_prefix=".mem_")
            atomic_write_text(local, "")

    def _entries_for(self, target: str) -> list[str]:
        return self.user_entries if target == "user" else self.memory_entries

    def _carry_meta(self, target: str, new_entry: str, old_entry: str = "") -> None:
        """Give a rewritten entry the metadata of the one it replaced.

        A replace/patch keeps ``scope`` (and kind) across the edit; otherwise the next
        write would silently drop the comment and the reset path would stop seeing it.
        """
        if not new_entry:
            return
        try:
            from agent.memory_index import split_meta

            body = split_meta(new_entry)[0]
        except Exception:
            return
        if not body:
            return
        try:
            old_body = split_meta(old_entry)[0] if old_entry else ""
        except Exception:
            old_body = ""
        previous = (self._meta_by_body.get(old_body, "") if old_body else "") or old_entry or ""
        if "<!-- mem" not in previous:
            # A hand-written legacy entry stays exactly as it was: only entries the
            # tool itself annotated carry metadata forward.
            return
        self._meta_by_body[body] = _annotate_entry(body, target, {}, previous)

    def _set_entries(self, target: str, entries: list[str]):
        """Keep clean bodies in memory; remember each entry's metadata comment for the
        next write (the file stays annotated, the store's API stays plain text)."""
        clean: list[str] = []
        for entry in entries:
            if not entry:
                clean.append(entry)
                continue
            try:
                from agent.memory_index import split_meta

                body, meta = split_meta(entry)
            except Exception:
                body, meta = entry, {}
            if meta and body:
                self._meta_by_body[body] = _annotate_entry(body, target, meta)
            clean.append(body if body else entry)
        setattr(self, "user_entries" if target == "user" else "memory_entries", clean)

    def _char_count(self, target: str) -> int:
        return len(ENTRY_DELIMITER.join(self._entries_for(target)))

    def _char_limit(self, target: str) -> int:
        return self.user_char_limit if target == "user" else self.memory_char_limit

    def _usage(self, target: str) -> str:
        return f"{self._char_count(target):,}/{self._char_limit(target):,}"

    def _usage_pct(self, target: str, current: int) -> str:
        limit = self._char_limit(target)
        return f"{min(100, int((current / limit) * 100)) if limit > 0 else 0}% — {current:,}/{limit:,} chars"

    def _failure_with_entries(self, target: str, message: str) -> dict[str, Any]:
        """Over-budget consolidation failure carrying the live entries so the model can consolidate."""
        return self._consolidation_failure(
            _error(message, "over_budget", current_entries=self._entries_for(target), usage=self._usage(target)))

    def _add_overflow(self, target: str, content: str, limit: int) -> dict[str, Any]:
        """A lone add over budget, legacy or one-item batch: the model has not consolidated yet,
        so the live entries come back (its prompt snapshot may predate other sessions' writes)."""
        over = len(ENTRY_DELIMITER.join(self._entries_for(target) + [content])) - limit
        return self._failure_with_entries(target, (
            f"Memory at {self._char_count(target):,}/{limit:,} chars; adding this entry ({len(content)} chars) "
            f"would exceed the limit by {over:,} chars. Retry as ONE 'operations' batch that "
            f"removes or shortens (patch) stale entries from current_entries below to free at least "
            f"{over:,} chars AND adds this entry — the limit is checked only on the batch result."))

    def _batch_failure(self, target: str, message: str, failure_class: str,
                       closest_entries: Optional[list[str]] = None) -> dict[str, Any]:
        """Batch-abort failure WITHOUT ``current_entries``: the store did not change and the
        caller already holds the inventory, so echoing it made each consolidation retry
        grow the context it was invoked to shrink (#97316). A zero-match op carries only
        its few ``closest_entries``."""
        return self._consolidation_failure(
            _error(message + " No operations were applied (batch is all-or-nothing).", failure_class,
                   usage=self._usage(target),
                   **({"closest_entries": closest_entries} if closest_entries else {})))

    def _mutate(self, target: str, mutate, *, skip_drift: bool = False) -> dict[str, Any]:
        """Lock, re-read from disk, run ``mutate(entries, limit)`` -> ``(new_entries, message)``
        or an error dict, then persist and return the success response. The reload aborts
        on an existing-but-unreadable file (even append-only ``add`` rewrites the whole
        file) and, unless *skip_drift*, refuses a write that adds or rewrites text while an
        entry is over the whole-file limit (it may hold free text a flush would discard). Drift check and parse use the SAME raw snapshot —
        a failed second read used to count as "no drift". The closure may return a
        third value, a dict merged into the success payload (``_error``'s ``**extra``
        convention) — e.g. the full text a replace overwrote (#117952). ANY dict the closure
        returns is passed through verbatim and nothing is persisted: error dicts, or the
        success payload of a read-only closure (``resolve_entry``, ``resolve_batch_entries``)."""
        from tools.context import host_feature_enabled
        if not host_feature_enabled("builtin_memory"):
            return {"success": False, "error": "Memory is not available to a hosted agent."}
        path = self._path_for(target)
        with self._file_lock(path):
            raw, read_ok = self._read_raw_checked(path)
            if not read_ok:
                return _read_failed_error(path)
            oversized = not skip_drift and self._has_oversized_entry(target, raw)
            # Entry text without the internal metadata comment, matching what the store
            # exposes and what the closure returns (a set-compare against raw metadata
            # would read every annotated entry as drift).
            from agent.memory_index import split_meta

            before = list(dict.fromkeys(
                body for body in (split_meta(entry)[0]
                                  for entry in self._entries_at(target, path, raw))
                if body))
            self._set_entries(target, before)
            FAILURE_CLASS.set("other")  # read below: only this closure's refusal counts
            result = mutate(self._entries_for(target), self._char_limit(target))
            if isinstance(result, dict):
                # Over budget beside an oversized entry: that entry is the obstacle, so report
                # the drift (with its snapshot) rather than a budget the model cannot meet.
                if oversized and result.get("success") is False and FAILURE_CLASS.get() == "over_budget":
                    return _drift_error(path, self._drift_backup(target, raw))
                return result
            extra_fields = dict(result[2]) if len(result) > 2 else {}
            # An oversized entry is either free text appended without a delimiter or an entry written before the limit was lowered. Pruning is the way
            # back under a lowered limit, so a write that only deletes entries proceeds; one that
            # drops an oversized entry keeps the snapshot first, as it may hold appended text.
            if oversized:
                if not set(result[0]) <= set(before):
                    return _drift_error(path, self._drift_backup(target, raw))
                limit = self._char_limit(target)
                if any(len(e) > limit for e in before if e not in result[0]):
                    bak = self._drift_backup(target, raw)
                    if bak.endswith(_BACKUP_FAILED):  # no copy, no delete of possibly glued text
                        return _drift_error(path, bak)
                    extra_fields["drift_backup"] = bak
            self._set_entries(target, result[0])
            from hermes_constants import mkdir_under_hermes_home

            mkdir_under_hermes_home(path.parent)
            self._write_file(path, result[0])
            self._after_write(target, before, result[0], extra_fields)
            return self._success_response(target, result[1], **extra_fields)

    def _after_write(self, target: str, before: list[str], after: list[str],
                     extra_fields: dict[str, Any]) -> None:
        """Archive what a successful write removed/rewrote, then refresh the index.

        Both steps are best-effort: the memory file is already safely written, and an
        archive or index failure must not turn that success into an error.
        """
        from contextlib import suppress

        from agent.memory_index import MemoryIndex, archive_entry

        path = self._path_for(target)
        if self._is_shared_path(path):
            # One shared copy: it is not this profile's memory, so it gets no per-profile
            # archive/index rows (the shared layer keeps its own audit trail).
            return
        memories = path.parent
        archived: set[str] = set()

        def _archive(entry: Any, reason: str, superseded_by: str = "") -> None:
            if not isinstance(entry, str) or not entry.strip() or entry in archived:
                return
            archived.add(entry)
            archive_entry(memories, entry, reason=reason, superseded_by=superseded_by)

        for item in extra_fields.pop("_archive", []) or []:
            with suppress(Exception):
                old, reason, by = item
                _archive(old, reason, by)
        for key, reason in (("replaced_entry", "edited"), ("patched_entry_before", "edited")):
            _archive(extra_fields.get(key), reason)
        for key, reason in (("replaced_entries", "edited"), ("removed_entries", "removed"),
                            ("patched_entries", "edited")):
            values = extra_fields.get(key)
            if isinstance(values, dict):
                for entry in values.values():
                    _archive(entry, reason)
        for entry in before:
            if entry not in after:
                _archive(entry, "removed")
        with suppress(Exception):
            MemoryIndex(memories).ensure(force=True)

    def add(self, target: str, content: str) -> dict[str, Any]:
        """Append a new entry. Returns error if it would exceed the char limit."""
        content = _redact_for_store(content.strip())
        if not content:
            return _error("Content cannot be empty.", "missing_content")
        if scan_error := _scan_memory_content(content):
            return _error(scan_error, "scan_blocked")
        shared = self._is_shared_target(target)
        if shared:
            content = self._decorate_shared_entry(content)
        # The entry text stays plain; its metadata comment rides in ``_meta_by_body``
        # and the write path re-attaches it (scope=user is what a reset archives).
        from agent.memory_index import split_meta

        if "<!-- mem" in content:
            body = split_meta(content)[0]
            annotated = content
        else:
            body = content
            annotated = _annotate_entry(content, target)
        if body:
            self._meta_by_body[body] = annotated
            content = body

        def _add(entries, limit):
            if content in entries:
                return self._success_response(target, "Entry already exists (no duplicate added).")
            if shared:
                from agent.shared_memory import profile_entry_body

                # Shared entries carry ``date · actor（kind）：`` markers that differ per
                # writer. Duplicates and near-duplicates are judged on the fact text alone.
                lookup = [profile_entry_body(entry) for entry in entries]
                new_text = profile_entry_body(content)
                if new_text in lookup:
                    return self._success_response(
                        target, "Entry already exists (no duplicate added).")
            else:
                lookup, new_text = entries, content
            # Conflict resolution: a corrected fact replaces the old wording instead of
            # sitting beside it. Near-identical wording is updated in place; the old line
            # goes to memories/archive/YYYY-MM.md with a reason.
            conflict = None
            with suppress(Exception):
                from agent.memory_index import covering_entry, find_conflict

                # A narrower restatement of something already stored adds nothing.
                if covering_entry(lookup, new_text):
                    return self._success_response(
                        target, "A fuller entry already covers this (nothing new written).")
                conflict = find_conflict(lookup, new_text)
            if conflict:
                actual = entries[conflict["index"]] if shared else conflict["entry"]
                if conflict["blocked"]:
                    return _error(
                        f"This entry conflicts with a protected memory ('{conflict['entry'][:80]}'). "
                        "Use memory(action='replace', old_text=<that entry>) to change the settled core deliberately.",
                        "conflict", matched_entry=actual)
                replaced = entries[: conflict["index"]] + [content] + entries[conflict["index"] + 1:]
                if len(ENTRY_DELIMITER.join(replaced)) > limit:
                    return self._failure_with_entries(target, (
                        f"Superseding the near-duplicate '{conflict['entry'][:60]}' with this entry would "
                        f"put memory at {len(ENTRY_DELIMITER.join(replaced)):,}/{limit:,} chars. Shorten it or "
                        "remove other stale entries in the same batch."))
                return replaced, "Entry superseded an outdated near-duplicate (old wording archived).", {
                    "_archive": [(actual, "superseded", content)]}
            if len(ENTRY_DELIMITER.join(entries + [content])) > limit:
                return self._add_overflow(target, content, limit)
            return entries + [content], "Entry added."
        # Append-only: skip the drift guard (appending never clobbers foreign
        # content) but still refuse a failed read — add rewrites the WHOLE file.
        return self._mutate(target, _add, skip_drift=True)

    def replace(self, target: str, old_text: str, new_content: str,
                matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Find the entry containing old_text (whole-entry exact match first) and
        replace the WHOLE entry with new_content — old_text only locates the entry;
        the matched span is not spliced into it."""
        new_content = _redact_for_store(new_content.strip())
        if not old_text.strip():
            return _error("old_text cannot be empty.", "missing_old_text")
        if not new_content:
            return _error("new_content cannot be empty. Use 'remove' to delete entries.", "missing_content")
        if scan_error := _scan_memory_content(new_content):
            return _error(scan_error, "scan_blocked")
        if self._is_shared_target(target):
            new_content = self._decorate_shared_entry(new_content)
        return self._edit(target, old_text.strip(), new_content, matched_entry)

    def patch(self, target: str, old_text: str, new_text: str,
              matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Find the entry containing *old_text* and replace that one span with *new_text*;
        the rest of the entry is preserved verbatim. This is the partial-edit shape
        ``replace`` deliberately is not (replace overwrites the WHOLE entry). A span that
        occurs more than once in the entry is rejected rather than edited everywhere."""
        if not (old_text or "").strip():
            return _error("old_text cannot be empty.", "missing_old_text")
        if new_text is None or not str(new_text).strip():
            return _error(f"new_text cannot be empty. {PATCH_DROP_HINT}", "missing_content")
        # The span keeps its whitespace: it is part of the text being replaced ("tea " -> "coffee ").
        return self._patch(target, old_text, _redact_for_store(str(new_text)), matched_entry)

    def _patch(self, target: str, old_text: str, new_text: str,
               matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Locked find-and-splice inside the matched entry (#124582)."""
        def _apply(entries, limit):
            idx = self._locate(entries, old_text, "patch", matched_entry)
            if isinstance(idx, dict):
                return idx
            before = entries[idx]
            after, message, failure_class = _patch_entry(before, old_text, new_text)
            if after is None:
                return _error(message, failure_class)
            patched = entries[:idx] + [after] + entries[idx + 1:]
            self._carry_meta(target, after, before)
            new_total = len(ENTRY_DELIMITER.join(patched))
            if new_total > limit:
                return self._failure_with_entries(target, (
                    f"Patch would put memory at {new_total:,}/{limit:,} chars. Shorten the new "
                    f"text, or 'remove' other stale or less important entries to make room "
                    f"(see current_entries below), then retry — all in this turn."))
            return patched, "Entry patched.", {
                "patched_entry_before": before, "patched_entry_after": after}
        return self._mutate(target, _apply)

    def remove(self, target: str, old_text: str, matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Remove the entry containing old_text substring."""
        if not old_text.strip():
            return _error("old_text cannot be empty.", "missing_old_text")
        return self._edit(target, old_text.strip(), None, matched_entry)

    def _locate(self, entries: list[str], old_text: str, verb: str, matched_entry: Optional[str] = None):
        """Index of the entry *old_text* selects, or the error dict the edit returns. A write
        staged for approval carries the FULL entry it was reviewed against (*matched_entry*):
        only that exact entry qualifies, so replay never hits a newer entry that still
        contains old_text."""
        if matched_entry is not None:
            idx = _pinned_index(entries, matched_entry)
            return idx if idx is not None else _error(_stale_entry_message(matched_entry), "stale_entry")
        idx, ambiguous = _find_unique_match(entries, old_text)
        if ambiguous:
            return _error(f"Multiple entries matched '{old_text}'. Be more specific.", "ambiguous",
                          matches=[entries[i][:80] + ("..." if len(entries[i]) > 80 else "")
                                   for i in _substring_matches(entries, old_text)])
        if idx is None:
            return self._consolidation_failure(_no_match_error(entries, old_text, verb, current_entries=entries))
        return idx

    def resolve_entry(self, target: str, old_text: str, verb: str) -> dict[str, Any]:
        """``{"success": True, "matched_entry": <full entry>}`` for the entry *old_text* selects
        now, read under the lock, or the error the direct edit would return."""
        def _resolve(entries, limit):
            idx = self._locate(entries, old_text.strip(), verb)
            return idx if isinstance(idx, dict) else {"success": True, "matched_entry": entries[idx]}
        return self._mutate(target, _resolve, skip_drift=True)

    def _edit(self, target: str, old_text: str, new_content: Optional[str],
              matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Locked replace (``new_content`` set) or remove (None) of the entry matching *old_text*."""
        def _apply(entries, limit):
            idx = self._locate(entries, old_text, "replace" if new_content else "remove", matched_entry)
            if isinstance(idx, dict):
                return idx
            replaced = entries[:idx] + ([] if new_content is None else [new_content]) + entries[idx + 1:]
            if new_content is None:
                return replaced, "Entry removed.", {"removed_entry": entries[idx]}
            self._carry_meta(target, new_content, entries[idx])
            new_total = len(ENTRY_DELIMITER.join(replaced))
            if new_total > limit:
                return self._failure_with_entries(target, (
                    f"Replacement {_over_limit(new_total, limit)}. Shorten the new content, or retry as ONE "
                    f"'operations' batch with this replace plus removes/shortenings of other stale entries "
                    f"(see current_entries below) — the limit is checked only on the batch result."))
            return replaced, "Entry replaced.", {"replaced_entry": entries[idx]}
        return self._mutate(target, _apply)

    @staticmethod
    def _apply_batch_op(working: list[str], act: str, content: str, old_text: str, pos: str,
                        matched_entry: Optional[str] = None, *,
                        shared: bool = False) -> tuple[Optional[str], Any, str, Optional[str]]:
        """Apply one batch op to *working*; return ``(error message, previous content, failure class,
        patched entry)`` — on a zero-match error the second value is that op's ``closest_entries``
        instead, and the fourth is the entry a patch produced (None for every other op).
        Previous content is captured before each replace/remove, under the store lock.
        It is published only after the entire batch has been validated and persisted.
        A staged op's *matched_entry* selects exactly that entry, as in ``_locate``.
        """
        if act == "add":
            if not content:
                return f"{pos}: content is required.", None, "missing_content", None
            if shared:
                from agent.shared_memory import profile_entry_body
                if profile_entry_body(content) not in [profile_entry_body(e) for e in working]:
                    working.append(content)
            elif content not in working:  # idempotent -- skip duplicate, don't fail the batch
                working.append(content)
            return None, None, "none", None
        if act not in ("replace", "remove", "patch"):
            return f"{pos}: unknown action. Use add, patch, or remove.", None, "invalid_args", None
        if not old_text.strip():
            return f"{pos}: old_text is required.", None, "missing_old_text", None
        if act == "replace" and not content:
            return (f"{pos}: content is required — set this operation object's own 'content' to the COMPLETE "
                    f"new entry (or use action='remove' to delete)."), None, "missing_content", None
        if act == "patch" and not content.strip():
            return (f"{pos}: content is required — set this operation object's own 'content' to the new "
                    f"text for the old_text span. {PATCH_DROP_HINT}"), None, "missing_content", None
        if matched_entry is not None:
            idx = _pinned_index(working, matched_entry)
            if idx is None:
                return f"{pos}: {_stale_entry_message(matched_entry)}", None, "stale_entry", None
        else:
            idx, ambiguous = _find_unique_match(working, old_text)
            if ambiguous:
                return (f"{pos}: '{old_text}' matched multiple distinct entries -- be more specific.", None,
                        "ambiguous", None)
            if idx is None:
                miss = _no_match_error(working, old_text, act)
                return f"{pos}: {miss['error']}", miss.get("closest_entries"), "no_match", None
        previous_content = working[idx]
        if act != "patch":
            working[idx:idx + 1] = [content] if act == "replace" else []
            return None, previous_content, "none", None
        patched, message, failure_class = _patch_entry(previous_content, old_text, content)
        if patched is None:
            return f"{pos}: {message}", None, failure_class, None
        working[idx:idx + 1] = [patched]
        return None, previous_content, "none", patched

    def apply_batch(self, target: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply add/replace/remove ops atomically against the FINAL budget, so one call
        can free space and add entries. All-or-nothing: any malformed / unmatched op or
        an over-limit result writes NOTHING and returns the first failure. Aborts do not
        echo ``current_entries`` — the store is unchanged and the model already has it."""
        return self._batch(target, operations, commit=True)

    def resolve_batch_entries(self, target: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Dry-run ``apply_batch`` under the lock without persisting: the same content scan,
        op walk, empty-store and budget checks, so it fails exactly where the direct batch
        would; on success ``{"success": True, "matched_entries": [...]}`` — per op, the FULL
        entry its replace/remove selects now (None for add), in batch order."""
        return self._batch(target, operations, commit=False)

    def _batch(self, target: str, operations: list[dict[str, Any]], *, commit: bool) -> dict[str, Any]:
        from tools.memory_tool import _memory_target_error
        if target_error := _memory_target_error(self, target, operations):
            return target_error
        if not operations:
            return _error("operations list is empty.", "invalid_args")
        ops = [dict(op) if isinstance(op, dict) else {} for op in operations]
        for op in ops:
            if op.get("action") in {"add", "replace", "patch"}:
                for key in ("content", "new_text"):
                    if isinstance(op.get(key), str) and op.get(key):
                        op[key] = _redact_for_store(op[key])
        shared = self._is_shared_target(target)
        if shared:
            for op in ops:
                if op.get("action") in {"add", "replace"} and op.get("content"):
                    op["content"] = self._decorate_shared_entry(op["content"])
        # Scan every add/replace content BEFORE touching disk -- one poisoned op rejects the batch.
        for i, op in enumerate(ops):
            scan_error = op.get("action") in {"add", "replace"} and op.get("content") and _scan_memory_content(op["content"])
            if scan_error:
                return _error(f"Operation {i + 1}: {scan_error}", "scan_blocked")

        def _apply(entries, limit):
            working = list(entries)  # only committed if the whole batch validates
            matched = []  # per op, the entry a replace/patch/remove selected (None for add)
            produced = {}  # 1-based op index -> the entry a patch produced
            for i, op in enumerate(ops):
                act = str(op.get("action") or "")
                content, old_text = op.get("content") or op.get("new_text") or "", op.get("old_text") or ""
                if act != "patch":  # whole-entry actions; a patch span keeps its whitespace
                    content, old_text = content.strip(), old_text.strip()
                msg, previous_content, failure_class, after = self._apply_batch_op(
                    working, act, content, old_text, f"Operation {i + 1} ({act or 'unknown'})",
                    op.get("matched_entry"), shared=shared)
                if msg:  # a failed op's second value is its closest_entries (or None)
                    return self._batch_failure(target, msg, failure_class, closest_entries=previous_content)
                matched.append(previous_content)
                if after is not None:
                    produced[i + 1] = after
                if act == "replace" and content:
                    self._carry_meta(target, content, previous_content or "")
                elif act == "patch" and after is not None:
                    self._carry_meta(target, after, previous_content or "")
                elif act == "add" and content and not shared and "<!-- mem" not in content:
                    # Zero fork: a batch add gets the same kind/date comment a single add does,
                    # so its kind (promise, decision, ...) is known when the prompt is built.
                    self._meta_by_body.setdefault(content, _annotate_entry(content, target))
            if entries and not working and not (len(ops) == 1 and ops[0].get("action") == "remove"):
                # #103419: a consolidation batch that removes the last entry would
                # commit an empty file as a normal successful write. Refuse; a batch of
                # exactly one remove is the deliberate single delete (operations[] is the
                # memory tool's only advertised shape), and unattended forks never get
                # that far: the #105921 delete gate stages their removes.
                label = self._path_for(target).name
                return self._batch_failure(target, (
                    f"Refusing to empty {label}: this batch would remove every entry from a "
                    f"previously non-empty store. Keep at least one entry — merge overlapping "
                    f"entries into a shorter one instead of removing the last one. To delete the "
                    f"final entry deliberately, remove it alone in a one-item batch."), "would_empty")
            new_total = len(ENTRY_DELIMITER.join(working))  # budget check against the FINAL state only
            # A remove-only batch or a lone duplicate add never grows the store, so like the
            # legacy remove/add it is not refused for excess left by a lowered cap.
            grows = not (all(op.get("action") == "remove" for op in ops)
                         or (len(ops) == 1 and working == entries))
            if grows and new_total > limit:
                if len(ops) == 1 and ops[0].get("action") == "add":  # the advertised single add
                    return self._add_overflow(target, (ops[0].get("content") or ops[0].get("new_text") or "").strip(), limit)
                return self._batch_failure(target, (
                    f"Applying all {len(operations)} operations {_over_limit(new_total, limit)} more. Add "
                    f"removes or shortening patches of other stale entries to the same batch, then retry."),
                    "over_budget")
            if not commit:
                return {"success": True, "matched_entries": matched}
            # op index -> full entry text its replace/remove selected (#117952), 1-based to
            # match the "Operation N" error numbering the model sees for failed ops.
            replaced, removed, patched = {}, {}, {}
            for i, (op, previous_content) in enumerate(zip(ops, matched), 1):
                if previous_content is not None:
                    result_map = {"replace": replaced, "patch": patched, "remove": removed}.get(op.get("action"))
                    if result_map is not None:
                        result_map[i] = previous_content
            replaced_fields = {"replaced_entries": replaced} if replaced else {}
            if patched:
                replaced_fields["patched_entries"] = patched
                replaced_fields["patched_entries_after"] = produced
            if removed:
                replaced_fields["removed_entries"] = removed
            return working, f"Applied {len(operations)} operation(s).", replaced_fields
        return self._mutate(target, _apply, skip_drift=not commit)

    def format_for_system_prompt(self, target: str) -> Optional[str]:
        """Frozen load-time snapshot (NOT live state — mid-session writes don't touch
        it, preserving the prefix cache); None if empty."""
        return self._system_prompt_snapshot.get(target, "") or None

    def _success_response(self, target: str, message: str | None = None, **extra) -> dict[str, Any]:
        """TERMINAL and WITHOUT the entries list: echoing entries invites the model to
        "find more to fix" and re-issue the same ops. A successful write resets the
        per-turn failure budget. ``**extra`` mirrors ``_error``'s convention — e.g. the
        full text a replace overwrote (#117952), deliberately visible despite the
        no-entries rule: silent data loss is the failure this field exists to prevent."""
        # A successful write means the consolidation loop made progress, so the per-turn failure budget
        # resets (the cap counts consecutive failures, not lifetime ones within a turn) (#42405).
        self._consolidation_failures = 0
        return {"success": True, "done": True, "target": target,
                "usage": self._usage_pct(target, self._char_count(target)),
                "entry_count": len(self._entries_for(target)), **({"message": message} if message else {}),
                **extra,
                "note": "Write saved. This update is complete — do not repeat it."}

    def _render_block(self, target: str, entries: list[str]) -> str:
        """System prompt block: header + usage indicator + entries ("" when empty)."""
        if not entries:
            return ""
        content, sep = ENTRY_DELIMITER.join(entries), "═" * 46
        title = MEMORY_BLOCK_HEADERS["user" if target == "user" else "memory"]
        body = content
        if target != "user":
            # Zero fork: what is between you and the person (promises, decisions, how you get
            # along, what you went through together) comes first, so it is read before the rest.
            from agent.memory_index import split_meta

            opened, bond, rest = [], [], []
            for entry in entries:
                kind = self._entry_kind_of(entry)
                shown = split_meta(entry)[0] or entry
                if kind == "open":
                    opened.append(shown)
                elif kind in BOND_KINDS:
                    bond.append(f"[{BOND_KIND_LABELS[kind]}] {shown}")
                else:
                    rest.append(entry)
            sections = []
            if opened:
                # Unfinished work outlives the conversation it started in: a new chat, a restart or
                # a compaction must not make it disappear, so it is read before anything else.
                sections.append(OPEN_SECTION_INTRO + ENTRY_DELIMITER.join(opened))
            if bond:
                sections.append("你们之间：\n" + ENTRY_DELIMITER.join(bond))
            if rest:
                sections.append(("其他：\n" if sections else "") + ENTRY_DELIMITER.join(rest))
            if sections:
                body = "\n\n".join(sections)
        return f"{sep}\n{title} [{self._usage_pct(target, len(content))}]\n{sep}\n{body}"

    def _entry_kind_of(self, entry: str) -> str:
        try:
            from agent.memory_index import entry_kind

            known = self._meta_by_body.get(entry, "") or entry
            if "<!-- mem" in known:
                return entry_kind(known)
            # A hand-written entry has no comment: read its kind from the wording.
            return _infer_entry_kind(entry)
        except Exception:
            return "fact"

    @staticmethod
    def _read_raw_checked(path: Path) -> tuple[str, bool]:
        """``(raw, read_ok)``; ``read_ok`` is False ONLY when the file EXISTS but can't be
        read. Decoding stays STRICT (``errors="replace"`` would hand callers a lossy view
        a save then persists); ``utf-8-sig`` strips a Notepad BOM off the first entry."""
        if not path.exists():
            return "", True
        try:
            # utf-8-sig strips a leading UTF-8 BOM (Notepad-edited memory files on Windows) and is
            # byte-identical to utf-8 otherwise. Plain utf-8 kept U+FEFF glued to the first entry,
            # corrupting matching/dedup for that entry forever (#10878 / PR #10888). Decode errors stay
            # STRICT on purpose: errors="replace" would hand read-modify-write callers a lossy view that a
            # subsequent save persists over the real bytes — the wipe class documented above. Undecodable
            # bytes must surface as read_ok=False.
            return path.read_text(encoding="utf-8-sig"), True
        except (OSError, UnicodeDecodeError):
            return "", False

    @staticmethod
    def _parse_entries(raw: str) -> list[str]:
        """Stripped, non-empty entries; splits on the FULL delimiter so a bare "§" survives."""
        return [e for e in (x.strip() for x in raw.split(ENTRY_DELIMITER)) if e]

    @staticmethod
    def _read_file(path: Path) -> list[str]:
        """Entries of a memory file ([] on any error). Read-only callers only; mutation
        paths use ``_read_raw_checked`` so they can refuse to overwrite an unreadable file."""
        return MemoryStore._parse_entries(MemoryStore._read_raw_checked(path)[0])

    def _write_file(self, path: Path, entries: list[str]):
        """Atomic temp-file + rename: readers never see a truncated file. Callers
        hold ``_file_lock`` (via ``_mutate``): a bare write from an earlier snapshot
        drops concurrent entries (#119668). Every entry is written with its
        ``<!-- mem ... -->`` comment attached (metadata is internal, not an entry)."""
        if self._is_shared_path(path):
            self._write_shared_profile(path, entries)
            return
        target = _store_target(path.name)
        annotated: list[str] = []
        for entry in entries:
            if not entry:
                annotated.append(entry)
                continue
            try:
                from agent.memory_index import split_meta

                body, meta = split_meta(entry)
            except Exception:
                body, meta = entry, {}
            if not body:
                annotated.append(entry)
                continue
            known = self._meta_by_body.get(body, "")
            if not known and not meta:
                # Hand-written or legacy entry the tool never annotated: leave it as is.
                annotated.append(body)
                continue
            line = _annotate_entry(body, target, meta, known)
            self._meta_by_body[body] = line
            annotated.append(line)
        try:
            atomic_write_text(path, ENTRY_DELIMITER.join(annotated), tmp_prefix=".mem_")
        except OSError as e:
            raise RuntimeError(f"Failed to write memory file {path}: {e}")

    def _write_shared_profile(self, path: Path, entries: list[str]) -> None:
        """Rewrite the shared profile's 相处积累 bullets; the rest of the file is untouched."""
        from agent.shared_memory import write_profile_entries

        raw, read_ok = self._read_raw_checked(path)
        if not read_ok:
            raise RuntimeError(f"Failed to read shared profile {path}")
        try:
            atomic_write_text(path, write_profile_entries(raw, entries), tmp_prefix=".mem_")
        except OSError as e:
            raise RuntimeError(f"Failed to write shared profile {path}: {e}")

    def _has_oversized_entry(self, target: str, raw: str) -> bool:
        """True when one entry in *raw* is longer than the whole-file limit. A tool write
        never produces one, so it is free-form text appended without delimiters, or an entry
        written before the limit was lowered. Layout differences (blank lines around ``§``,
        empty entries, padding) are NOT drift: parsing only strips whitespace, so the flush
        loses nothing but whitespace, and refusing there blocked every replace/remove on a
        hand-formatted file for good (#107270)."""
        path = self._path_for(target)
        try:
            from agent.memory_index import split_meta

            entries = [split_meta(entry)[0] for entry in self._entries_at(target, path, raw)]
        except Exception:
            entries = self._entries_at(target, path, raw)
        return max(map(len, entries), default=0) > self._char_limit(target)

    def _drift_backup(self, target: str, raw: str) -> str:
        """``.bak.<ts>[.<n>]`` snapshot of *raw* before a drift refusal or a delete that drops an
        oversized entry. Created exclusively: two snapshots in the same second never overwrite
        each other, since a later delete's snapshot no longer holds what an earlier one removed."""
        path = self._path_for(target)
        stem = path.suffix + f".bak.{int(time.time())}"
        n = 0
        while True:
            bak_path = path.with_suffix(stem + (f".{n}" if n else ""))
            try:
                with open(bak_path, "x", encoding="utf-8") as fh:
                    fh.write(raw)
                return str(bak_path)
            except FileExistsError:
                n += 1
            except OSError:
                return str(bak_path) + _BACKUP_FAILED
