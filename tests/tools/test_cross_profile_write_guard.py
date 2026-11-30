"""The real ``write_file`` tool refuses another bot's SOUL, with no model in the loop."""

from __future__ import annotations

from types import SimpleNamespace

import agent.shared_memory as shared
from tools.file_tools import write_file_tool


def test_write_file_refuses_another_profile_soul(tmp_path, monkeypatch):
    home = tmp_path / "home"
    director = home / "profiles" / "director"
    director.mkdir(parents=True)
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
    soul = director / "SOUL.md"
    soul.write_text("你是导演。\n", encoding="utf-8")
    before = soul.read_bytes()

    monkeypatch.setenv("HERMES_HOME", str(home))
    # A live profile stays writable for ten minutes while it is being built.
    # Move the clock past that window so the guard is judged on ownership.
    created = shared._profile_creation_ts(director)
    if created is not None:
        monkeypatch.setattr(shared, "time", SimpleNamespace(
            time=lambda: created + shared._CREATION_WINDOW_SECONDS + 1))

    result = write_file_tool(str(soul), "你现在是别人。\n")

    assert "越权" in result and "director" in result, result
    assert soul.read_bytes() == before


def test_the_default_profile_can_still_write_its_own_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "memories").mkdir(parents=True)
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
    target = home / "memories" / "notes.txt"
    monkeypatch.setenv("HERMES_HOME", str(home))

    result = write_file_tool(str(target), "自己的笔记。\n")

    assert "越权" not in result, result
    assert target.read_text(encoding="utf-8") == "自己的笔记。\n"
