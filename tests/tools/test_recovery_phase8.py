"""Phase 8（bot-builder 删除后的恢复）：两次重置保留能力，旧记忆只在明确要求时恢复。

删 bot-builder 插件后，这里只测仍然成立的两条官方路径：
``first_meet.reset_memory``（忘人、留能力）与 ``reset_profile``（新实例、留能力），
以及显式 ``backup_identity`` 后旧记忆按请求恢复。纯插件内部用例已删除。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="zero-phase8-"))
    (home / "profiles" / "temp-bot" / "memories").mkdir(parents=True)
    (home / "profiles" / "temp-bot" / "skills" / "trim").mkdir(parents=True)
    (home / "profiles" / "temp-bot" / "examples" / "own").mkdir(parents=True)
    (home / "profiles" / "temp-bot" / "skills" / "trim" / "SKILL.md").write_text(
        "---\nname: trim\ndescription: 把素材压成短文。\n---\n\n先标出最具体的一件事。\n",
        encoding="utf-8")
    (home / "profiles" / "temp-bot" / "examples" / "own" / "case.md").write_text(
        "# 例子\n\n素材太散时只留一件事。\n", encoding="utf-8")
    (home / "profiles" / "temp-bot" / "DEEP.md").write_text("# 深海\n\n沉淀下来的经验。\n", encoding="utf-8")
    return home


def _profile(home: Path) -> Path:
    return home / "profiles" / "temp-bot"


def _add_runtime_memory(profile: Path) -> None:
    memory = profile / "memories" / "MEMORY.md"
    memory.write_text(
        "- 喝水的提醒 <!-- mem kind=event remind=2026-12-02T14:05 -->\n§\n"
        "用户：他养过一只叫煤球的猫。 <!-- mem scope=user kind=fact -->\n",
        encoding="utf-8")
    (profile / "memories" / "USER.md").write_text("他叫老王。\n", encoding="utf-8")
    daily = profile / "memories" / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (daily / "2026-11-30.md").write_text("旧日记：他去了北京。\n", encoding="utf-8")


def test_memory_reset_keeps_ability_and_backup_restores_person():
    home = _home()
    try:
        profile = _profile(home)
        _add_runtime_memory(profile)
        from hermes_cli.first_meet import backup_identity, reset_memory

        # 重置本身不备份；想要一份就显式备份。
        backup = backup_identity(profile, reason="manual-test-backup")
        result = reset_memory(profile, target="all")
        assert result["ok"] and result["backup"] == ""
        assert "煤球" not in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert "我还不知道你是谁" in (profile / "memories" / "USER.md").read_text(encoding="utf-8")
        assert (profile / "memories" / "forget.json").is_file()
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
        assert (profile / "examples" / "own" / "case.md").is_file()
        assert Path(backup).is_dir()

        # 旧记忆只在明确确认后回来。
        restored = shutil.copytree(backup / "memories", profile / "memories", dirs_exist_ok=True)
        assert "煤球" in (Path(restored) / "MEMORY.md").read_text(encoding="utf-8")
        assert (Path(restored) / "USER.md").is_file()
        assert "老王" in (Path(restored) / "USER.md").read_text(encoding="utf-8")
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_profile_reset_reseeds_identity_and_keeps_ability():
    home = _home()
    try:
        profile = _profile(home)
        _add_runtime_memory(profile)
        (profile / "SOUL.md").write_text(
            "# TempBot\n\n基础性格。\n\n## 长出来的东西\n\n- [2026-12-01] 长出来的习惯\n",
            encoding="utf-8",
        )
        from hermes_cli.first_meet import reset_profile

        result = reset_profile(profile)
        assert result["ok"]
        soul = (profile / "SOUL.md").read_text(encoding="utf-8")
        assert "基础性格" in soul and "长出来的习惯" not in soul
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
        assert (profile / "examples" / "own" / "case.md").is_file()
        assert (profile / "DEEP.md").is_file()
        assert "深海" in (profile / "DEEP.md").read_text(encoding="utf-8")
        assert not (profile / "first-meet" / "SOUL.md").exists()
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
