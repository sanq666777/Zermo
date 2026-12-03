"""Phase 5e first-meet seeds and new-instance resets.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_first_meet_phase5.py
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

try:  # pytest is optional in the packaged runtime; the direct runner works without it.
    import pytest
except ImportError:  # pragma: no cover
    pytest = None


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="hermes-firstmeet-"))
    return home


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _seed_profile(home: Path) -> None:
    _write(home / "SOUL.md", "# Zero\n\n我是 Zero，一个住在机器里的小女孩。\n\n## 长出来的东西\n")
    _write(home / "WRITING.md", "# 写作\n\n## 实战区\n\n")
    _write(home / "DEEP.md", "# 深海\n")
    _write(home / "profile.yaml",
           "display_name: Zero\ndescription: 默认机器人\n"
           "ui_meta:\n  hermes-bots:\n    title: Zero\n    shape: blobatar\n    pinned: true\n")
    _write(home / "assets" / "avatar.png", "png-bytes")
    _write(home / "skills" / "douyin-publish" / "SKILL.md", "# 发布\n")
    _write(home / "examples" / "own" / "cover.md", "# 封面卡\n")
    _write(home / "memories" / "MEMORY.md",
           "项目：发布一律先 dryRun <!-- mem kind=method -->\n§\n"
           "用户：他喜欢结论先行 <!-- mem scope=user kind=preference -->\n")
    _write(home / "memories" / "USER.md", "他叫老王。\n§\n他住在上海。\n")
    _write(home / "memories" / "daily" / "2020-01-01.md", "旧日记：他去了北京，吃了烤鸭。")
    from agent.memory_index import archive_entry

    archive_entry(home / "memories", "旧归档：他养过一只叫煤球的猫。",
                  reason="superseded", when="2019-12-15")


def _recall(home: Path, query: str) -> str:
    from agent.memory_index import MemoryIndex

    return "\n".join(item.body for item in MemoryIndex(home / "memories").recall(query, limit=5))


def test_first_meet_seeds_are_written_once():
    home = _home()
    try:
        from hermes_cli.first_meet import ensure_seeds

        paths = ensure_seeds(home)
        assert "soul" not in paths
        user = Path(paths["user"])
        assert user.is_file()
        assert not (home / "first-meet" / "SOUL.md").exists()
        assert "我还不知道你是谁" in user.read_text(encoding="utf-8")
        for bucket in ("mistakes", "own", "external"):
            assert (home / "examples" / bucket).is_dir()

        user.write_text("# 我自己的初见画像\n", encoding="utf-8")
        ensure_seeds(home)
        assert user.read_text(encoding="utf-8") == "# 我自己的初见画像\n"
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_reset_memory_forgets_person_and_keeps_project_knowledge():
    home = _home()
    try:
        from hermes_cli.first_meet import reset_memory

        _seed_profile(home)
        assert "旧日记" in _recall(home, "旧日记")
        assert "旧归档" in _recall(home, "旧归档")

        result = reset_memory(home, target="all")
        assert result["ok"] and result["archived"] >= 2, result

        user = (home / "memories" / "USER.md").read_text(encoding="utf-8")
        assert "我还不知道你是谁" in user and "老王" not in user
        memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert "dryRun" in memory and "结论先行" not in memory

        # A reset keeps no separate copy of the person it forgot: removed entries
        # live on only in the deep-sea archive below.
        assert result["backup"] == "", result
        assert not list((home / "backups").glob("reset-*"))

        marker = json.loads((home / "memories" / "forget.json").read_text(encoding="utf-8"))
        assert marker["forget_before"] and result["forget_before"] == marker["forget_before"]

        assert "旧日记" not in _recall(home, "旧日记")
        assert "旧归档" not in _recall(home, "旧归档")
        assert "dryRun" in _recall(home, "dryRun")
        archived = "\n".join(p.read_text(encoding="utf-8")
                             for p in (home / "memories" / "archive").glob("*.md"))
        assert "reason=forgot-user" in archived

        # Deleting the cache must not bring the forgotten wording back.
        (home / "memories" / "index.db").unlink()
        assert "旧日记" not in _recall(home, "旧日记")
        assert "老王" not in _recall(home, "老王")

        # Ability is untouched by a memory reset.
        assert (home / "skills" / "douyin-publish" / "SKILL.md").is_file()
        assert (home / "examples" / "own" / "cover.md").is_file()
        assert "我是 Zero" in (home / "SOUL.md").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_reset_profile_returns_identity_and_keeps_ability():
    home = _home()
    try:
        import hermes_cli.first_meet as first_meet

        _seed_profile(home)
        (home / "SOUL.md").write_text(
            "# Zero\n\n我是 Zero，一个住在机器里的小女孩。\n\n## 长出来的东西\n\n"
            "- [2026-12-01] 长出来的旧习惯\n",
            encoding="utf-8",
        )
        original = first_meet._archive_sessions
        first_meet._archive_sessions = lambda h: {"archived": 2}
        try:
            result = first_meet.reset_profile(home)
        finally:
            first_meet._archive_sessions = original

        soul = (home / "SOUL.md").read_text(encoding="utf-8")
        assert "我是 Zero" in soul
        assert "长出来的旧习惯" not in soul
        assert not (home / "assets" / "avatar.png").exists()

        import hermes_yaml as yaml

        meta = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8")) or {}
        assert meta.get("display_name") == "新实例"
        assert not meta.get("description")
        bots = (meta.get("ui_meta") or {}).get("hermes-bots") or {}
        assert "title" not in bots and "shape" not in bots
        assert bots.get("pinned") is True

        assert result["daily_archived"]
        assert list((home / "memories" / "archive").glob("reset-*/daily/2020-01-01.md"))
        assert result["sessions"] == {"archived": 2}

        assert (home / "skills" / "douyin-publish" / "SKILL.md").is_file()
        assert (home / "examples" / "own" / "cover.md").is_file()
        assert (home / "WRITING.md").is_file() and (home / "DEEP.md").is_file()
        assert result["backup"] == ""
        assert not list((home / "backups").glob("reset-*"))
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_profile_creation_seeds_first_meet():
    home = _home()
    try:
        from hermes_cli.profiles_initialization import finish_profile_layout

        # Minimal config so the layout helper can run its best-effort branches.
        _write(home / "config.yaml", "_config_version: 54\n")
        finish_profile_layout(home, no_skills=True, clone_all=False, description=None)
        assert not (home / "first-meet" / "SOUL.md").exists()
        assert (home / "first-meet" / "USER.md").is_file()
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
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_main())
