"""One copy of the owner profile: the USER memory target writes shared/USER.md."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.shared_memory import (
    DEFAULT_USER, profile_entries, profile_entry_actor, profile_entry_body)
from tools.memory_tool_store import MemoryStore


def _root(tmp_path: Path) -> Path:
    (tmp_path / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
    (tmp_path / "memories").mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "USER.md").write_text(DEFAULT_USER, encoding="utf-8")
    return tmp_path


def _store(tmp_path: Path, monkeypatch, memory_dir: Path) -> MemoryStore:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: memory_dir)
    store = MemoryStore()
    store.load_from_disk()
    return store


def test_user_target_writes_the_shared_profile_with_actor_marker(tmp_path, monkeypatch):
    root = _root(tmp_path)
    store = _store(root, monkeypatch, root / "memories")

    result = store.add("user", "主人喜欢先看结论。")
    assert result["success"], result

    text = (root / "shared" / "USER.md").read_text(encoding="utf-8")
    assert "主人喜欢先看结论" in text
    entries = profile_entries(text)
    assert any("Zero" in entry and "先看结论" in entry for entry in entries), entries
    # No second copy beside the bot's own memories.
    assert not (root / "memories" / "USER.md").exists()


def test_two_bots_write_one_file_and_reset_keeps_the_other(tmp_path, monkeypatch):
    from hermes_cli.first_meet import _reset_shared_profile

    root = _root(tmp_path)
    director_home = root / "profiles" / "director"
    (director_home / "memories").mkdir(parents=True)
    (director_home / "profile.yaml").write_text("display_name: 导演\n", encoding="utf-8")

    zero = _store(root, monkeypatch, root / "memories")
    assert zero.add("user", "主人在上海。")["success"]
    him = _store(root, monkeypatch, director_home / "memories")
    assert him.add("user", "主人看片先看分镜。")["success"]

    text = (root / "shared" / "USER.md").read_text(encoding="utf-8")
    assert "主人在上海" in text and "主人看片先看分镜" in text

    reset = _reset_shared_profile(director_home)
    assert reset["removed"] == 1, reset
    text = (root / "shared" / "USER.md").read_text(encoding="utf-8")
    assert "主人在上海" in text          # Zero's observation survives
    assert "主人看片先看分镜" not in text  # the director forgot its own


def test_replace_keeps_a_marker_on_the_rewritten_entry(tmp_path, monkeypatch):
    root = _root(tmp_path)
    director_home = root / "profiles" / "director"
    (director_home / "memories").mkdir(parents=True)
    store = _store(root, monkeypatch, director_home / "memories")
    assert store.add("user", "主人习惯晚上剪片。")["success"]
    assert store.replace("user", "晚上剪片", "主人习惯清晨剪片。")["success"]

    entries = profile_entries((root / "shared" / "USER.md").read_text(encoding="utf-8"))
    assert len(entries) == 1
    assert entries[0].startswith("2") and "director：" in entries[0]
    assert "清晨剪片" in entries[0] and "晚上剪片" not in entries[0]


def test_legacy_local_user_is_merged_once_then_cleared(tmp_path, monkeypatch):
    root = _root(tmp_path)
    local = root / "memories" / "USER.md"
    local.write_text("主人讨厌反复确认。\n§\n主人养了一只猫。\n", encoding="utf-8")

    store = _store(root, monkeypatch, root / "memories")
    text = (root / "shared" / "USER.md").read_text(encoding="utf-8")
    assert "主人讨厌反复确认" in text and "主人养了一只猫" in text
    assert local.read_text(encoding="utf-8") == ""

    # A later load must not duplicate the merged facts.
    again = _store(root, monkeypatch, root / "memories")
    entries = profile_entries((root / "shared" / "USER.md").read_text(encoding="utf-8"))
    assert sum("讨厌反复确认" in entry for entry in entries) == 1
    assert "讨厌反复确认" in again.format_for_system_prompt("user")


def test_migration_skips_the_first_meet_placeholder(tmp_path, monkeypatch):
    root = _root(tmp_path)
    (root / "memories" / "USER.md").write_text("我还不知道你是谁，先跟我说说你自己吧。", encoding="utf-8")
    _store(root, monkeypatch, root / "memories")
    text = (root / "shared" / "USER.md").read_text(encoding="utf-8")
    assert "我还不知道你是谁" not in text


def test_supersede_compares_the_body_not_the_marker(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _seed_line(root, "- 2020-01-01 · director（观察）：主人习惯晚上剪片。")
    store = _store(root, monkeypatch, root / "memories")

    result = store.add("user", "主人习惯晚上剪片子。")
    assert result["success"], result
    assert "superseded" in (result.get("message") or "")
    entries = profile_entries((root / "shared" / "USER.md").read_text(encoding="utf-8"))
    assert len(entries) == 1
    assert "Zero" in entries[0] and "晚上剪片子" in entries[0]


def _seed_line(root: Path, line: str) -> None:
    path = root / "shared" / "USER.md"
    text = path.read_text(encoding="utf-8").rstrip() + "\n" + line + "\n"
    path.write_text(text, encoding="utf-8")


def test_actor_is_parsed_from_the_line_prefix_and_body_ignores_it():
    line = "2026-12-01 · director（观察）：主人看片先看分镜。"
    assert profile_entry_actor(line) == "director"
    assert profile_entry_body(line) == "主人看片先看分镜。"
    old = "2026-11-30 · 来自 Zero 的记忆：主人喜欢结论先行。"
    assert profile_entry_actor(old) == "Zero"
    assert profile_entry_body(old) == "主人喜欢结论先行。"
    assert profile_entry_actor("没有标记的一行") == ""


def test_duplicates_are_judged_on_the_body_not_the_actor_prefix(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _seed_line(root, "- 2020-01-01 · director（观察）：主人讨厌反复确认。")
    store = _store(root, monkeypatch, root / "memories")

    result = store.add("user", "主人讨厌反复确认。")
    assert result["success"], result
    assert "already exists" in (result.get("message") or "")
    entries = profile_entries((root / "shared" / "USER.md").read_text(encoding="utf-8"))
    assert sum("讨厌反复确认" in entry for entry in entries) == 1

    # The batch path dedupes on the body too.
    batch = store.apply_batch("user", [{"action": "add", "content": "主人讨厌反复确认。"}])
    assert batch["success"], batch
    entries = profile_entries((root / "shared" / "USER.md").read_text(encoding="utf-8"))
    assert sum("讨厌反复确认" in entry for entry in entries) == 1
