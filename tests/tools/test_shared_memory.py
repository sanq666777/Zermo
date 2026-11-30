"""Shared memory: accumulated user profile, bot roster, notes, permission boundary.

Run directly (no pytest in the packaged runtime):
    PYTHONPATH=. python tests/tools/test_shared_memory.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from agent.shared_memory import (  # noqa: E402
    SharedMemory, cross_profile_denied, shared_protected_reason)


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="zero-shared-"))
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
    (home / "profile.yaml").write_text("display_name: Zero\n", encoding="utf-8")
    (home / "memories").mkdir()
    (home / "memories" / "USER.md").write_text(
        "他喜欢结论先行。\n§\n他住在上海，时区 GMT+8。\n", encoding="utf-8")

    director = home / "profiles" / "director"
    director.mkdir(parents=True)
    (director / "profile.yaml").write_text(
        "display_name: 导演\ndescription: 只负责把一场戏拆成成立的空间关系。\n", encoding="utf-8")
    (director / "SOUL.md").write_text("你是导演。\n", encoding="utf-8")
    (director / "skills" / "blocking").mkdir(parents=True)
    (director / "skills" / "blocking" / "SKILL.md").write_text("排站位。\n", encoding="utf-8")
    (home / "bot-recipes").mkdir()
    (home / "bot-recipes" / "director.json").write_text(
        json.dumps({"schema": "hermes-zero.bot-recipe/2", "packs": ["director"]}), encoding="utf-8")
    return home


def _zero(home: Path) -> SharedMemory:
    return SharedMemory(root=home, actor_home=home, actor="default")


def _director(home: Path) -> SharedMemory:
    return SharedMemory(root=home, actor_home=home / "profiles" / "director", actor="director")


def test_ensure_seeds_files_and_roster():
    home = _home()
    try:
        memory = _zero(home).ensure()
        for name in ("USER.md", "USER-REFERENCE.md", "RULES.md", "BOTS.md"):
            assert (memory.directory / name).is_file(), name
        roster = (memory.directory / "BOTS.md").read_text(encoding="utf-8")
        assert "`default`" in roster and "`director`" in roster
        assert "只负责把一场戏拆成成立的空间关系" in roster
        assert "director" in roster and "blocking" in roster
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_profile_accumulates_from_zero_memory_and_does_not_duplicate():
    home = _home()
    try:
        memory = _zero(home).ensure()
        user = (memory.directory / "USER.md").read_text(encoding="utf-8")
        assert "他喜欢结论先行" in user and "他住在上海" in user

        again = memory.sync_profile_from_memory()
        assert again["added"] == 0, again

        (home / "memories" / "USER.md").write_text(
            "他喜欢结论先行。\n§\n他住在上海，时区 GMT+8。\n§\n他养了一只叫煤球的猫。\n",
            encoding="utf-8")
        added = memory.sync_profile_from_memory()
        assert added["added"] == 1, added
        user = (memory.directory / "USER.md").read_text(encoding="utf-8")
        assert user.count("煤球") == 1
        state = json.loads((memory.directory / ".profile-sync.json").read_text(encoding="utf-8"))
        assert len(state["merged"]) >= 3
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_any_bot_can_add_an_observation_to_the_profile():
    home = _home()
    try:
        memory = _director(home)
        res = memory.profile_add("主人看片时习惯先看分镜，再听声音。")
        assert res["ok"], res
        user = (memory.directory / "USER.md").read_text(encoding="utf-8")
        assert "主人看片时习惯先看分镜" in user
        assert "director（观察）" in user
        assert "profile_add" in (memory.directory / "audit.log").read_text(encoding="utf-8")

        duplicate = memory.profile_add("主人看片时习惯先看分镜，再听声音。")
        assert duplicate["ok"] and duplicate.get("duplicate"), duplicate
        assert user.count("先看分镜") == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_notes_are_shared_but_each_bot_has_its_own_lane():
    home = _home()
    try:
        zero, director = _zero(home), _director(home)
        assert zero.note("我把下一场的分镜交给导演。", topic="派活")["ok"]
        assert director.note("收到，先把走位排出来。", topic="接活")["ok"]
        assert (director.directory / "notes" / "default.md").is_file()
        assert (director.directory / "notes" / "director.md").is_file()
        notes = director.show("notes")["notes"]
        assert "交给导演" in notes and "先把走位排出来" in notes
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_only_zero_applies_rules_and_a_human_must_approve():
    home = _home()
    try:
        director, zero = _director(home), _zero(home)
        proposed = director.propose("rules", "# 共享规矩\n\n1. 主人最高。\n", reason="补一条")
        assert proposed["ok"], proposed
        refused = director.apply(target="rules", content="1. 机器人自己说了算。", confirm=True)
        assert not refused["ok"] and "越权" in refused["error"], refused
        assert "机器人自己说了算" not in (director.directory / "RULES.md").read_text(encoding="utf-8")

        preview = zero.apply(target="rules", content="# 共享规矩\n\n1. 主人最高。\n")
        assert preview.get("dry_run") is True, preview
        assert "主人最高" not in (zero.directory / "RULES.md").read_text(encoding="utf-8")

        denied = zero.apply(target="rules", content="# 共享规矩\n\n1. 主人最高。\n",
                            confirm=True, approve=lambda label: "主人拒绝了")
        assert not denied["ok"] and "拒绝" in denied["error"], denied
        assert "主人最高" not in (zero.directory / "RULES.md").read_text(encoding="utf-8")

        applied = zero.apply(proposal=proposed["id"], confirm=True, approve=lambda label: None)
        assert applied["ok"], applied
        rules = (zero.directory / "RULES.md").read_text(encoding="utf-8")
        assert "主人最高" in rules
        assert Path(applied["archive"]).is_file()
        proposal_text = (zero.directory / "proposals" / f"{proposed['id']}.md").read_text(encoding="utf-8")
        assert "accepted" in proposal_text
        assert "apply" in (zero.directory / "audit.log").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_profile_rewrite_is_zero_only_and_archived():
    home = _home()
    try:
        director = _director(home)
        refused = director.profile_replace("# 新画像\n\n主人是谁不重要。\n", confirm=True)
        assert not refused["ok"] and "越权" in refused["error"], refused

        zero = _zero(home).ensure()
        text = "# 主人画像（共享正本）\n\n## 偏好\n\n- 主人喜欢直接的结果，不喜欢空话。\n"
        preview = zero.profile_replace(text)
        assert preview.get("dry_run") is True, preview
        res = zero.profile_replace(text, confirm=True, approve=lambda label: None)
        assert res["ok"], res
        assert "主人喜欢直接的结果" in (zero.directory / "USER.md").read_text(encoding="utf-8")
        assert Path(res["archive"]).is_file()
        assert "他喜欢结论先行" in Path(res["archive"]).read_text(encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_cross_bot_memory_is_blocked_and_shared_writes_need_the_human():
    home = _home()
    try:
        director_home = home / "profiles" / "director"
        denied = cross_profile_denied(home / "memories" / "USER.md",
                                      root=home, actor_home=director_home, actor="director")
        assert denied and "越权" in denied
        denied_shared = cross_profile_denied(home / "shared" / "RULES.md",
                                             root=home, actor_home=director_home, actor="director")
        assert denied_shared and "shared_memory" in denied_shared
        own = cross_profile_denied(director_home / "memories" / "USER.md",
                                   root=home, actor_home=director_home, actor="director")
        assert own is None

        zero = _zero(home).ensure()
        assert cross_profile_denied(zero.directory / "RULES.md",
                                    root=home, actor_home=home, actor="default") is None
        protected = shared_protected_reason(zero.directory / "RULES.md", root=home)
        assert protected and "RULES.md" in protected
        other_memory = shared_protected_reason(director_home / "memories" / "USER.md", root=home)
        assert other_memory and "director" in other_memory
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_context_text_has_profile_roster_notes_rules_and_is_bounded():
    home = _home()
    try:
        (home / "memories" / "USER.md").write_text("他很在意结果。\n", encoding="utf-8")
        memory = _director(home)
        memory.note("分镜已经排好，等主人确认。", topic="进度")
        text = memory.context_text()
        assert "共享记忆" in text and "主人画像" in text
        assert "`director`" in text and "`default`" in text
        assert "他很在意结果" in text
        assert "分镜已经排好" in text
        assert "共享规矩" in text
        assert len(text) < 12000
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_context_text_skips_quoted_headers_and_the_rule_reminder():
    home = _home()
    try:
        memory = _zero(home).ensure()
        text = memory.context_text()
        assert "这份画像所有机器人都能读" not in text
        assert "这份文件由 shared_memory 自动刷新" not in text
        assert "共享规矩只能由主人在明确同意后" not in text
        assert "写笔记或补充画像用" in text
        # The files keep those lines for people reading them.
        user_raw = (memory.directory / "USER.md").read_text(encoding="utf-8")
        assert "> 这份画像所有机器人都能读" in user_raw
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_proposal_traversal_is_rejected_and_nothing_is_written():
    home = _home()
    try:
        zero = _zero(home).ensure()
        before = (zero.directory / "RULES.md").read_text(encoding="utf-8")
        res = zero.apply(proposal="../../outside", confirm=True, approve=lambda label: None)
        assert not res["ok"], res
        assert (zero.directory / "RULES.md").read_text(encoding="utf-8") == before
        assert not (home / "outside.md").exists()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_roster_refreshes_when_a_bot_is_added():
    home = _home()
    try:
        memory = _zero(home).ensure()
        assert "`newbot`" not in memory.roster_text()
        newbot = home / "profiles" / "newbot"
        newbot.mkdir()
        (newbot / "profile.yaml").write_text(
            "display_name: 新机器人\ndescription: 只负责把长文压成短文。\n", encoding="utf-8")
        (newbot / "SOUL.md").write_text("你是写短文的。\n", encoding="utf-8")
        text = memory.refresh_roster()
        assert "`newbot`" in text and "只负责把长文压成短文" in text
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_tool_handler_returns_json_for_show():
    home = _home()
    try:
        import tools.shared_memory_tool as tool

        memory = _zero(home)
        original = tool.SharedMemory
        tool.SharedMemory = lambda: memory
        try:
            payload = json.loads(tool.shared_memory_tool("show", section="roster"))
        finally:
            tool.SharedMemory = original
        assert payload["ok"] and payload["actor"] == "default"
        assert "`director`" in payload["roster"]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_context_text_keeps_the_newest_profile_and_note_lines():
    """六十条以后，进提示词的是最新的末尾，不是最早的开头。"""
    home = _home()
    try:
        memory = _zero(home)
        memory.ensure()
        profile = memory.path("USER.md")
        profile.write_text("\n".join(
            f"- 第{i}条：他喜欢先把结论说清楚，再按顺序讲过程，不要跳步骤。" for i in range(1, 61)
        ) + "\n", encoding="utf-8")
        lane = home / "shared" / "notes" / "default.md"
        lane.write_text("\n".join(
            f"- 笔记{i}：进度已经同步，下一步等主人确认再发。" for i in range(1, 61)
        ) + "\n", encoding="utf-8")

        text = memory.context_text()
        assert "第60条" in text, text[-500:]
        assert "第1条" not in text
        assert "笔记60" in text
        assert "笔记1：" not in text
        assert "更早的已省略" in text
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _main() -> int:
    failures = 0
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_main())
