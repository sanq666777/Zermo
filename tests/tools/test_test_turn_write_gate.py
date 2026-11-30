"""A ``[测试]`` turn may read anything but must not write long-term memory.

The review gate (batch 2) stops the learning loop; these checks cover the tools the
model can still call directly inside that turn. The turn's own message is bound by
``build_turn_context`` and read through a ContextVar, so the gate follows the message,
not the session.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="hermes-testturn-"))
    (home / "memories").mkdir()
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
    return home


def _enter(home: Path) -> str:
    previous = os.environ.get("HERMES_HOME")
    os.environ["HERMES_HOME"] = str(home)
    return previous or ""


def _leave(previous: str) -> None:
    if previous:
        os.environ["HERMES_HOME"] = previous
    else:
        os.environ.pop("HERMES_HOME", None)


def test_test_turn_blocks_memory_shared_and_growth_writes():
    home = _home()
    previous = _enter(home)
    try:
        from agent.review_signals import bind_current_user_text
        from agent.shared_memory import SharedMemory
        from tools.memory_tool import memory_tool
        from tools.memory_tool_store import MemoryStore

        bind_current_user_text("[测试] 以后回复都用英文。")
        store = MemoryStore()

        payload = json.loads(memory_tool(action="add", content="测试条目", store=store))
        assert payload.get("success") is False, payload
        assert payload.get("reason") == "test_mode", payload
        assert "测试模式" in payload.get("error", ""), payload
        assert store.recall_context("测试条目") == ""  # nothing reached disk
        memory_path = home / "memories" / "MEMORY.md"
        assert not memory_path.exists() or not memory_path.read_text(encoding="utf-8").strip()

        shared = SharedMemory(root=home, actor_home=home, actor="default").ensure()
        assert shared.profile_add("测试观察")["reason"] == "test_mode"
        assert shared.note("测试笔记")["reason"] == "test_mode"
        lane = shared.directory / "notes" / "default.md"
        assert not lane.exists() or "测试笔记" not in lane.read_text(encoding="utf-8")

        soul = json.loads(memory_tool(target="soul", content="测试性格", store=store))
        assert soul.get("reason") == "test_mode", soul
        card = json.loads(memory_tool(target="card", content="测试写作", old_text="旧写法", store=store))
        assert card.get("reason") == "test_mode", card
        note = json.loads(memory_tool(target="note", content="测试笔记", store=store))
        assert note.get("reason") == "test_mode", note

        # An ordinary turn is unaffected: the same tools write normally.
        bind_current_user_text("记住：发布前先跑 dryRun 演练。")
        ok = json.loads(memory_tool(action="add", content="发布前先跑 dryRun 演练", store=store))
        assert ok.get("success") is True, ok
        assert "dryRun" in memory_path.read_text(encoding="utf-8")
    finally:
        from agent.review_signals import bind_current_user_text

        bind_current_user_text("")  # never leak the test turn into later tests
        _leave(previous)
        shutil.rmtree(home, ignore_errors=True)


def test_reads_stay_available_under_the_gate():
    home = _home()
    previous = _enter(home)
    try:
        from agent.review_signals import bind_current_user_text
        from tools.memory_tool import MEMORY_SCHEMA
        from tools.memory_tool_store import MemoryStore

        store = MemoryStore()
        store.add("memory", "服务器A跑nginx，端口 80")
        bind_current_user_text("[测试] 看看记忆")

        assert "nginx" in store.recall_context("服务器A")
        # Reads are not tool actions anymore: they go through read_file / the prompt.
        assert "examples_recall" not in json.dumps(MEMORY_SCHEMA, ensure_ascii=False)
    finally:
        from agent.review_signals import bind_current_user_text

        bind_current_user_text("")
        _leave(previous)
        shutil.rmtree(home, ignore_errors=True)
