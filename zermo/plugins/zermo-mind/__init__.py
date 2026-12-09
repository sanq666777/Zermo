"""zermo-mind: Zermo's thinking layer on top of official Hermes, through public plugin APIs only.

Selected with ``memory.provider: zermo-mind`` in the profile's config.yaml. The built-in MEMORY.md /
USER.md keep working and stay the owner of facts; this provider adds what official Hermes does not
have (``zermo/merge/zermo-mind-design.md``):

* new conversation: recent chats (where the last one stopped) and the unfinished-work list;
* every turn: recall of memory not already in the prompt, example cards when asked for a precedent,
  and the "现在" line (mood, heart light), the task contract, a courage note;
* after a turn: mood, courage, task-contract bookkeeping, and an unfinished-work review when the
  ending hands work off or the chat has grown crowded;
* ``pre_verify`` / ``post_tool_call`` / ``transform_llm_output``: the delivery gate.

Every piece fails open: an error here must never break a turn.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Optional

from agent.memory_provider import MemoryProvider

logger = logging.getLogger(__name__)

PROVIDER_NAME = "zermo-mind"
_ENTRY_DELIMITER = "\n§\n"
_EXAMPLE_REQUEST_WORDS = ("例子", "案例", "先例", "以前怎么", "以前是怎么", "有没有类似的案例")
_EXAMPLE_INJECT_MAX_CHARS = 1200
_RECALL_BUDGET = 1600

# One index.db per memories dir; a rebuild and a recall racing on Windows collide on index.db.tmp.
_index_locks: dict[str, threading.Lock] = {}
_index_locks_guard = threading.Lock()


def _index_lock(path: Path) -> threading.Lock:
    key = str(path).lower()
    with _index_locks_guard:
        return _index_locks.setdefault(key, threading.Lock())


class _SessionState:
    """Per-session scratch the ported modules keep on what they call ``agent``."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._memory_store = True  # task_contract only builds contracts where memory exists
        self._persist_disabled = False
        self.turns = 0
        self.messages = 0
        self.last_snapshot_turn = -100
        self.recalled: set[str] = set()
        self.examples_seen: set[tuple[str, str]] = set()
        # delivery gate bookkeeping (post_tool_call order within one turn)
        self._turn_seq = 0
        self._turn_tool_calls = 0
        self._turn_last_mutation_seq = -1
        self._turn_verify_seq = -1
        self._turn_verify_cmd = ""
        self._turn_had_related_call = False
        self._turn_user_text = ""
        self.files_changed: set[str] = set()
        self.unverified_note = ""


class ZermoMindProvider(MemoryProvider):
    """One instance per agent; every path is bound from ``initialize(hermes_home=...)``."""

    def __init__(self) -> None:
        self._home: Optional[Path] = None
        self._data: Optional[Path] = None
        self._session_id = ""
        self._snapshot: set[str] = set()
        self._states: dict[str, _SessionState] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- identity / setup

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def is_available(self) -> bool:
        return True

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        home = kwargs.get("hermes_home")
        self._home = Path(home) if home else None
        self._data = (self._home / "zermo-mind") if self._home else None
        self._session_id = session_id or ""
        if self._data is not None:
            try:
                self._data.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning("zermo-mind: cannot create %s: %s", self._data, exc)
        self._snapshot = self._prompt_entries()
        _register_provider(self)
        threading.Thread(target=self._ensure_index, name="zermo-mind-index", daemon=True).start()
        logger.info("[zermo-mind] initialized home=%s session=%s", self._home, self._session_id[:16])

    def on_session_switch(self, new_session_id: str, **kwargs: Any) -> None:
        self._session_id = new_session_id or self._session_id

    def _state(self, session_id: str = "") -> _SessionState:
        key = session_id or self._session_id or "_"
        with self._lock:
            state = self._states.get(key)
            if state is None:
                state = self._states[key] = _SessionState(key)
            return state

    def _memories_dir(self) -> Optional[Path]:
        return (self._home / "memories") if self._home else None

    def _prompt_entries(self) -> set[str]:
        """MEMORY.md / USER.md entries already frozen into the prompt: recall never repeats them."""
        out: set[str] = set()
        mem = self._memories_dir()
        if mem is None:
            return out
        for name in ("MEMORY.md", "USER.md"):
            try:
                raw = (mem / name).read_text(encoding="utf-8-sig")
            except OSError:
                continue
            for entry in raw.split(_ENTRY_DELIMITER):
                entry = entry.strip()
                if entry:
                    out.add(entry)
        return out

    def _ensure_index(self) -> None:
        mem = self._memories_dir()
        if mem is None or not mem.is_dir():
            return
        try:
            from .zm.memory_index import MemoryIndex

            with _index_lock(mem):
                MemoryIndex(mem).ensure()
        except Exception:
            logger.debug("zermo-mind index ensure failed", exc_info=True)

    # ---------------------------------------------------------------- prompt

    def system_prompt_block(self) -> str:
        parts: list[str] = []
        try:
            from .zm.core_rules import CONSTITUTION, PREMISE_CHECK_GUIDANCE

            parts.extend([CONSTITUTION, PREMISE_CHECK_GUIDANCE])
        except Exception:
            logger.debug("zermo-mind core rules failed", exc_info=True)
        notice = self._take_growth_notice()
        if notice:
            parts.append(notice)
        try:
            from .zm import shared

            block = shared.context_block(self._home)
            if block:
                parts.append(block)
        except Exception:
            logger.debug("zermo-mind shared block failed", exc_info=True)
        try:
            from .zm import open_work

            block = open_work.render_block(self._data)
            if block:
                parts.append(block)
        except Exception:
            logger.debug("zermo-mind open-work block failed", exc_info=True)
        try:
            from .zm.recent_conversations import recent_conversations_block

            block = recent_conversations_block(self._home, self._session_id)
            if block:
                parts.append(block)
        except Exception:
            logger.debug("zermo-mind recent block failed", exc_info=True)
        return "\n\n".join(parts)

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        state = self._state(session_id)
        state._turn_user_text = query or ""
        parts: list[str] = []
        try:
            from .zm import task_contract

            task_contract.maybe_open_from_user(state, query or "")
        except Exception:
            logger.debug("task contract open failed", exc_info=True)
        recall, hits = self._recall(query, state)
        now_line = self._now_line(query, state, recall_hits=hits)
        if now_line:
            parts.append(now_line)
        if recall:
            parts.append(recall)
        for module in ("task_contract", "courage"):
            try:
                text = __import__(f"{__name__}.zm.{module}", fromlist=["recall_text"]).recall_text(state)
                if text:
                    parts.append(text)
            except Exception:
                logger.debug("%s recall failed", module, exc_info=True)
        examples = self._example_block(query, state)
        if examples:
            parts.append(examples)
        return "\n\n".join(parts)

    def _recall(self, query: str, state: _SessionState) -> tuple[str, int]:
        mem = self._memories_dir()
        if not query or not query.strip() or mem is None or not mem.is_dir():
            return "", 0
        try:
            from .zm.memory_index import _DEEP_TIME_WORDS, MemoryIndex, search_deep

            index = MemoryIndex(mem)
            exclude = self._snapshot | state.recalled
            with _index_lock(mem):
                hits = index.recall(query, exclude=exclude, limit=3, budget_chars=_RECALL_BUDGET)
                deep = []
                if not hits and any(word in query for word in _DEEP_TIME_WORDS):
                    deep = search_deep(index.dir, query, limit=3, exclude=exclude)
                if hits:
                    state.recalled.update(hit.body for hit in hits)
                    index.record_use(hit.rowid for hit in hits)
        except Exception:
            logger.debug("zermo-mind recall failed", exc_info=True)
            return "", 0
        labels = {"user": "用户", "memory": "记忆"}
        lines: list[str] = []
        for hit in hits:
            where = ("当日记事" if hit.source == "daily" else
                     ("已过时" if hit.status == "superseded" or hit.source == "archive" else labels.get(hit.target, "记忆")))
            when = f" · {hit.when[:10]}" if hit.when else ""
            lines.append(f"- [{where} · {hit.kind}{when}] {hit.body}")
        for hit in deep:
            lines.append(f"- [深海{(' · ' + hit.when[:10]) if hit.when else ''}] {hit.body}")
        if lines:
            logger.info("[zermo-mind] recall hits=%d deep=%d", len(hits), len(deep))
        return "\n".join(lines), len(hits) + len(deep)

    def _now_line(self, query: str, state: _SessionState, *, recall_hits: int) -> str:
        """The 现在 line: what is being handled + current mood + what the heart light lit."""
        try:
            from .zm import heart_light, mood
            from .zm.internal_prompts import is_internal
            from .zm.main_agent import is_zero

            if self._home is None or not is_zero(self._home):
                return ""
            heart_light.update(self._home, query=query, recall_hits=recall_hits)
            doing = "" if is_internal(query) else " ".join((query or "").split())[:28]
            parts = [f"现在：正在处理「{doing}」"] if doing else []
            mood_text = mood.describe(self._home, session_key=state.session_id)
            if mood_text:
                parts.append(mood_text[:75])
            light = heart_light.describe(self._home)
            if light:
                parts.append(light[:85])
            line = "；".join(parts)
            return line if len(line) <= 220 else line[:218] + "…"
        except Exception:
            logger.debug("now line skipped", exc_info=True)
            return ""

    def _example_block(self, query: str, state: _SessionState) -> str:
        if not query or len(query) < 8 or not any(word in query for word in _EXAMPLE_REQUEST_WORDS):
            return ""
        if self._home is None:
            return ""
        try:
            from .zm.example_library import ExampleLibrary, render_cards

            result = ExampleLibrary(self._home).recall(query, limit=6)
            cards = [c for c in (result.get("cards") or [])
                     if (str(c.get("bucket", "")), str(c.get("id", ""))) not in state.examples_seen][:2]
            text = render_cards(cards)
        except Exception:
            logger.debug("example recall skipped", exc_info=True)
            return ""
        if not text:
            return ""
        state.examples_seen.update((str(c.get("bucket", "")), str(c.get("id", ""))) for c in cards)
        block = ("<example-reference>\n[System note: 以下是以前真实案例里的经验和做法，供参考，按当下情况判断，不是规定。]\n"
                 + text.strip() + "\n</example-reference>")
        return block if len(block) <= _EXAMPLE_INJECT_MAX_CHARS else block[:_EXAMPLE_INJECT_MAX_CHARS - 1] + "…"

    # ---------------------------------------------------------------- after a turn

    def sync_turn(self, user_content: str, assistant_content: str, *, session_id: str = "",
                  messages: Optional[list] = None) -> None:
        state = self._state(session_id)
        state.turns += 1
        state.messages = len(messages or [])
        user_text, reply = str(user_content or ""), str(assistant_content or "")
        try:
            from .zm import courage

            courage.observe_turn(state, user_text, reply, messages)
        except Exception:
            logger.debug("courage observe failed", exc_info=True)
        try:
            from .zm import task_contract

            task_contract.note_turn_end(state)
        except Exception:
            logger.debug("task contract turn end failed", exc_info=True)
        self._reset_turn(state)
        threading.Thread(target=self._after_turn, args=(state, user_text, reply, list(messages or [])),
                         name="zermo-mind-after-turn", daemon=True).start()

    def _reset_turn(self, state: _SessionState) -> None:
        state._turn_seq = 0
        state._turn_tool_calls = 0
        state._turn_last_mutation_seq = -1
        state._turn_verify_seq = -1
        state._turn_verify_cmd = ""
        state._turn_had_related_call = False
        state.files_changed = set()
        state.unverified_note = ""

    def _after_turn(self, state: _SessionState, user_text: str, reply: str, messages: list) -> None:
        """Off the turn thread: mood (with a one-line model reason) and the unfinished-work review."""
        from .zm.main_agent import learning_disabled

        if learning_disabled(user_text):
            return
        try:
            from .zm import mood

            layer = mood.record_turn(self._home, user_text, reply, session_key=state.session_id)
            if layer is not None:
                force = not layer.get("reason") or abs(float(layer.get("delta") or 0.0)) > 0.0
                mood.write_reason(self._home, user_text, reply, session_key=state.session_id,
                                  min_interval_seconds=0.0 if force else 300.0)
        except Exception:
            logger.debug("mood update failed", exc_info=True)
        try:
            from .zm import open_work

            reason = open_work.review_due(state, reply, self._data)
            if reason and self._data is not None:
                logger.info("[open-work] review due: %s (turn %d)", reason, state.turns)
                open_work.run_review(self._data, messages, reason=reason, session_id=state.session_id)
        except Exception:
            logger.debug("open-work review failed", exc_info=True)

    def on_memory_write(self, action: str, target: str, content: str,
                        metadata: Optional[dict[str, Any]] = None) -> None:
        threading.Thread(target=self._ensure_index, name="zermo-mind-index", daemon=True).start()

    def on_pre_compress(self, messages: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        try:
            from .zm import task_contract

            block = task_contract.summary_block(self._state())
            if block:
                parts.append(block)
        except Exception:
            pass
        try:
            from .zm import open_work

            block = open_work.render_block(self._data)
            if block:
                parts.append(block)
        except Exception:
            pass
        return "\n\n".join(parts)

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        state = self._state()
        if state.turns >= 3 and self._data is not None:
            try:
                from .zm import open_work

                open_work.run_review(self._data, messages, reason="session-end", session_id=state.session_id)
            except Exception:
                logger.debug("open-work session-end review failed", exc_info=True)

    def _take_growth_notice(self) -> str:
        """A SOUL change from the daily growth pass, shown once so the owner is told what changed."""
        if self._data is None:
            return ""
        path = self._data / "growth_notice.txt"
        try:
            text = path.read_text(encoding="utf-8").strip()
            path.unlink()
        except OSError:
            return ""
        return ("## 你的灵魂刚长了一点\n" + text
                + "\n在合适的时候用一句话告诉主人你在灵魂里加了什么、为什么；他说不要，就改回去。") if text else ""

    # ---------------------------------------------------------------- tools

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        from .zm.open_work import TOOL_SCHEMA
        from .zm import shared

        return [TOOL_SCHEMA, _CARD_SCHEMA, _SOUL_SCHEMA, shared.NOTE_SCHEMA]

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> str:
        try:
            if tool_name == "open_work":
                from .zm import open_work

                result = open_work.apply(self._data, str(args.get("action") or ""), item_id=str(args.get("id") or ""),
                                         text=str(args.get("text") or ""), session_id=self._session_id)
            elif tool_name == "growth_card":
                from .zm.growth_memory import write_card

                fields = {k: args.get(k, "") for k in ("scene", "problem", "anti", "example", "why", "alternative",
                                                       "switch", "pitfall", "result", "boundary", "domain", "bucket")}
                result = write_card(str(args.get("example") or ""), str(args.get("old_text") or ""), fields,
                                    home=self._home)
            elif tool_name == "soul_growth":
                from .zm.growth_memory import write_personality

                result = write_personality(str(args.get("content") or ""), home=self._home)
            elif tool_name == "shared_note":
                from .zm import shared

                result = shared.add_note(self._home, str(args.get("text") or ""), topic=str(args.get("topic") or ""))
            else:
                result = {"success": False, "error": f"unknown tool {tool_name}"}
        except Exception as exc:
            logger.warning("zermo-mind tool %s failed: %s", tool_name, exc)
            result = {"success": False, "error": str(exc)}
        return json.dumps(result, ensure_ascii=False, default=str)


_CARD_SCHEMA = {
    "name": "growth_card",
    "description": (
        "Save a reusable lesson as a card, recalled the next time a similar case comes up. Use it when this "
        "turn produced a method that worked for a real reason (bucket 'own'), or a mistake / rejected approach "
        "/ the owner said 'that's wrong' (bucket 'mistakes'). Required: scene, example (the good or wrong "
        "move), why. When the owner corrected tone, structure, length or phrasing, pass old_text = the wording "
        "they rejected and example = the wording that replaced it. Skip one-off task narratives."),
    "parameters": {
        "type": "object",
        "properties": {
            "bucket": {"type": "string", "enum": ["own", "mistakes"]},
            "scene": {"type": "string"}, "example": {"type": "string"}, "why": {"type": "string"},
            "problem": {"type": "string"}, "anti": {"type": "string"}, "alternative": {"type": "string"},
            "pitfall": {"type": "string"}, "boundary": {"type": "string"}, "domain": {"type": "string"},
            "old_text": {"type": "string"},
        },
        "required": ["example"],
    },
}

_SOUL_SCHEMA = {
    "name": "soul_growth",
    "description": (
        "Propose one line of growth for your SOUL — who you are or how you relate — only when a pattern has "
        "already settled in memory (it is refused otherwise; single-turn corrections belong in memory or a "
        "card). At most one per day. A daily pass drops near-duplicates and anything that conflicts with the "
        "core rules, merges the rest into SOUL.md, and you tell the owner what changed."),
    "parameters": {"type": "object", "properties": {"content": {"type": "string"}}, "required": ["content"]},
}


# ------------------------------------------------------------------ delivery gate hooks
# The memory provider is per agent, the hooks are process-wide: hooks find the provider whose
# session they serve through this registry.

_providers: dict[str, ZermoMindProvider] = {}
_providers_lock = threading.Lock()


def _register_provider(provider: ZermoMindProvider) -> None:
    with _providers_lock:
        _providers[provider._session_id or id(provider).__str__()] = provider


def _state_for(session_id: str) -> Optional[_SessionState]:
    with _providers_lock:
        for provider in _providers.values():
            if session_id in provider._states or provider._session_id == session_id:
                return provider._state(session_id)
    return None


def _on_post_tool_call(**kwargs: Any) -> None:
    state = _state_for(str(kwargs.get("session_id") or ""))
    if state is None:
        return
    try:
        from .zm import deliver_gate

        deliver_gate.note_tool(state, str(kwargs.get("tool_name") or ""), kwargs.get("args"),
                               kwargs.get("result"), status=str(kwargs.get("status") or ""))
    except Exception:
        logger.debug("deliver-gate bookkeeping failed", exc_info=True)


def _on_pre_verify(**kwargs: Any) -> Any:
    state = _state_for(str(kwargs.get("session_id") or ""))
    if state is None:
        return None
    try:
        from .zm import deliver_gate

        return deliver_gate.on_pre_verify(state, attempt=int(kwargs.get("attempt") or 0),
                                          changed_paths=kwargs.get("changed_paths") or [])
    except Exception:
        logger.debug("deliver-gate pre_verify failed", exc_info=True)
        return None


def _on_transform_llm_output(**kwargs: Any) -> Any:
    state = _state_for(str(kwargs.get("session_id") or ""))
    if state is None or not state.unverified_note:
        return None
    text = kwargs.get("response_text") or kwargs.get("output") or kwargs.get("text")
    if not isinstance(text, str) or state.unverified_note in text:
        return None
    note, state.unverified_note = state.unverified_note, ""
    return text.rstrip() + "\n\n" + note


def _sleep_task(run: Any) -> Optional[str]:
    """Idle pass for the main agent: DEEP.md sleep consolidation, then the daily SOUL growth merge."""
    from hermes_constants import get_hermes_home

    home = Path(get_hermes_home())
    notes: list[str] = []
    try:
        from .zm.memory_metabolism import run_sleep

        result = run_sleep(home)
        result.pop("_plans", None)
        notes.append(f"sleep: {json.dumps({k: v for k, v in result.items() if isinstance(v, (int, str))}, ensure_ascii=False)[:160]}")
    except Exception as exc:
        logger.warning("zermo-mind sleep pass failed: %s", exc)
    try:
        from .zm.soul_exam import run_daily_soul_exam

        outcome = run_daily_soul_exam(home)
        if outcome and outcome.get("merged"):
            data = home / "zermo-mind"
            data.mkdir(parents=True, exist_ok=True)
            (data / "growth_notice.txt").write_text(str(outcome.get("line") or ""), encoding="utf-8")
            notes.append("soul: merged")
    except Exception as exc:
        logger.warning("zermo-mind soul growth pass failed: %s", exc)
    return "; ".join(notes) or None


def register(ctx) -> None:
    ctx.register_memory_provider(ZermoMindProvider())
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("pre_verify", _on_pre_verify)
    ctx.register_hook("transform_llm_output", _on_transform_llm_output)
    try:
        ctx.register_idle_task("sleep", _sleep_task, interval_hours=20, min_idle_hours=1.0)
    except Exception as exc:
        logger.warning("zermo-mind: idle task not registered: %s", exc)
