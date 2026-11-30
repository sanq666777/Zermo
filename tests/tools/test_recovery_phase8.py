"""Phase 8: two resets keep ability, rebuild recovers, old memory only on request.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_recovery_phase8.py
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "app"
BUILDER_PATH = ROOT / "data" / "seed" / "plugins" / "bot-builder" / "builder.py"
PACK = ROOT / "data" / "seed" / "bot-packs" / "director"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

_spec = importlib.util.spec_from_file_location("zero_bot_builder_phase8", BUILDER_PATH)
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)


class FakeRunner:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.calls: list[list[str]] = []

    def __call__(self, cmd, timeout=240):
        self.calls.append(list(cmd))
        ok = {"code": 0, "stdout": "", "stderr": ""}
        if len(cmd) >= 4 and cmd[1:3] == ["profile", "create"]:
            directory = self.home / "profiles" / cmd[3]
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")
            return ok
        if "config" in cmd and "set" in cmd:
            at = cmd.index("set")
            profile = cmd[cmd.index("-p") + 1]
            key, value = cmd[at + 1], cmd[at + 2]
            directory = self.home / "profiles" / profile
            text = (directory / "config.yaml").read_text(encoding="utf-8") if (directory / "config.yaml").is_file() else ""
            section, field = key.split(".", 1)
            if f"{section}:" not in text:
                text += f"{section}:\n"
            text += f"  {field}: {value}\n"
            (directory / "config.yaml").write_text(text, encoding="utf-8")
            return ok
        return ok


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="zero-phase8-"))
    shutil.copytree(PACK, home / "bot-packs" / "director")
    skill = home / "skills" / "delegate-crew"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: delegate-crew\ndescription: 派活\n---\n\n把能并行的活拆给子智能体。\n",
        encoding="utf-8",
    )
    return home


def _setup(home: Path):
    runner = FakeRunner(home)
    builder._run, builder._hermes_exe = runner, lambda: "hermes"
    return builder.BotBuilder(None, home=home), runner


def _blueprint(name="temp-bot", avatar=""):
    return {
        "name": name,
        "display_name": "临时机器人",
        "purpose": "只负责把一段素材整理成一条能直接发的短文。",
        "soul": (
            "你是一个只做短文的写作者。别人给你素材，你先判断它够不够撑起一条短文，"
            "不够就问，不编。动笔时先找素材里最具体的一件事，用这件事开头，"
            "剩下的都围着它收。写完自己念一遍，像不像人说的话，不像就改。"
            "你不做选题、不做排期，也不替别人改别的稿子。"
        ),
        "skills": [{
            "name": "trim",
            "description": "把一段素材压成一条短文。",
            "body": (
                "先读素材，标出最具体的一个动作或一句话。再判断它能不能独立成篇："
                "缺前因就问，缺结果就留白。动笔只写这一件事，开头直接进动作，"
                "中间不解释，结尾落在变化上。写完删掉所有形容词，再念一遍。"
            ),
        }],
        "acceptance": [
            "给一段两百字的素材，输出一条可以发的短文，不要超过三百字。",
            "素材前后矛盾时，先指出矛盾再问，不要自己选一个。",
        ],
        "memory": [
            "项目：发布一律先 dryRun <!-- mem kind=method -->",
            "用户：他喜欢结论先行 <!-- mem scope=user kind=preference -->",
        ],
        "examples": [{
            "scene": "素材太散",
            "problem": "一条短文塞了三件事",
            "example": "只留最具体的那件事。",
            "why": "读者只记得住一个动作。",
            "domain": "写作",
        }],
        "packs": [],
        "avatar_path": avatar,
    }


def _add_runtime_memory(profile: Path, memory_entry: str, user_text: str, daily_text: str) -> None:
    memory = profile / "memories" / "MEMORY.md"
    text = memory.read_text(encoding="utf-8") if memory.is_file() else ""
    memory.write_text(text.rstrip() + "\n§\n" + memory_entry + "\n", encoding="utf-8")
    (profile / "memories" / "USER.md").write_text(user_text, encoding="utf-8")
    daily = profile / "memories" / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (daily / "2026-11-30.md").write_text(daily_text, encoding="utf-8")


def _reset_profile(home: Path, profile: Path):
    import hermes_cli.first_meet as first_meet

    original = first_meet._archive_sessions
    first_meet._archive_sessions = lambda h: {"archived": 0}
    try:
        return first_meet.reset_profile(profile)
    finally:
        first_meet._archive_sessions = original


def test_memory_backups_lists_rebuild_backup_with_old_memory():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        profile = home / "profiles" / "temp-bot"
        _add_runtime_memory(profile, "用户：他养过一只叫煤球的猫。 <!-- mem scope=user kind=fact -->",
                            "他叫老王。\n", "旧日记：他去了北京。")
        assert bot.rebuild("temp-bot", confirm=True)["ok"]

        assert "煤球" not in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert not (profile / "memories" / "USER.md").is_file() or "老王" not in (
            profile / "memories" / "USER.md").read_text(encoding="utf-8")

        listing = bot.memory_backups("temp-bot")
        assert listing["ok"] and listing["backups"], listing
        row = listing["backups"][0]
        assert row["kind"] == "rebuild" and row["memory_entries"] >= 2
        assert row["daily_files"] == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_restore_memory_needs_explicit_confirm_and_stays_in_backups():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        profile = home / "profiles" / "temp-bot"
        _add_runtime_memory(profile, "用户：他养过一只猫。 <!-- mem scope=user kind=fact -->",
                            "他叫老王。\n", "旧日记。")
        assert bot.rebuild("temp-bot", confirm=True)["ok"]
        backup = bot.memory_backups("temp-bot")["backups"][0]["path"]

        preview = bot.restore_memory("temp-bot", backup)
        assert preview.get("dry_run") is True, preview
        user_path = profile / "memories" / "USER.md"
        assert not user_path.is_file() or "老王" not in user_path.read_text(encoding="utf-8")

        outside = home / "outside"
        outside.mkdir()
        (outside / "memories").mkdir()
        (outside / "memories" / "USER.md").write_text("外面\n", encoding="utf-8")
        refused = bot.restore_memory("temp-bot", str(outside), confirm=True)
        assert refused["ok"] is False and "backups" in refused["errors"][0], refused
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_restore_memory_brings_old_person_back_and_keeps_ability():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        profile = home / "profiles" / "temp-bot"
        _add_runtime_memory(profile, "用户：他养过一只叫煤球的猫。 <!-- mem scope=user kind=fact -->",
                            "他叫老王。\n", "旧日记：他去了北京。")
        assert bot.rebuild("temp-bot", confirm=True)["ok"]
        backup = bot.memory_backups("temp-bot")["backups"][0]["path"]

        res = bot.restore_memory("temp-bot", backup, confirm=True)
        assert res["ok"], res
        assert "memories/MEMORY.md" in res["replaced"] and "memories/USER.md" in res["replaced"]
        assert "煤球" in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert "老王" in (profile / "memories" / "USER.md").read_text(encoding="utf-8")
        assert (profile / "memories" / "daily" / "2026-11-30.md").is_file()
        assert Path(res["before_this_restore"]).is_dir()
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
        assert (profile / "skills" / "delegate-crew" / "SKILL.md").is_file()
        assert (profile / "examples" / "own").is_dir()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_memory_reset_then_restore_returns_person_memory():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        profile = home / "profiles" / "temp-bot"
        _add_runtime_memory(profile, "用户：他养过一只叫煤球的猫。 <!-- mem scope=user kind=fact -->",
                            "他叫老王。\n§\n他住在上海。\n", "旧日记：他去了北京。")

        from hermes_cli.first_meet import backup_identity, reset_memory

        # A reset no longer backs itself up, so a wanted copy is taken explicitly.
        backup = backup_identity(profile, reason="manual-test-backup")
        reset = reset_memory(profile, target="all")
        assert reset["ok"] and reset["backup"] == ""
        assert "我还不知道你是谁" in (profile / "memories" / "USER.md").read_text(encoding="utf-8")
        assert "煤球" not in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert "dryRun" in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert (profile / "memories" / "forget.json").is_file()

        listing = bot.memory_backups("temp-bot")
        assert listing["backups"], listing

        res = bot.restore_memory("temp-bot", str(backup), confirm=True)
        assert res["ok"], res
        assert "老王" in (profile / "memories" / "USER.md").read_text(encoding="utf-8")
        assert "煤球" in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert not (profile / "memories" / "forget.json").exists()
        assert res["cleared_forget"] is True
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_profile_reset_reseeds_identity_and_keeps_ability():
    home = _home()
    try:
        bot, _runner = _setup(home)
        avatar = home / "face.png"
        avatar.write_bytes(b"png-bytes")
        assert bot.create(_blueprint(avatar=str(avatar)), confirm=True)["ok"]
        profile = home / "profiles" / "temp-bot"
        (profile / "DEEP.md").write_text("# 深海\n\n沉淀下来的经验。\n", encoding="utf-8")
        (profile / "WRITING.md").write_text("# 写作\n\n自己的写法。\n", encoding="utf-8")
        assert (profile / "assets" / "avatar.png").is_file()

        res = _reset_profile(home, profile)
        assert res["ok"]
        soul = (profile / "SOUL.md").read_text(encoding="utf-8")
        assert "我刚醒来" in soul and "只做短文的写作者" not in soul
        assert not (profile / "assets" / "avatar.png").exists()
        import hermes_yaml as yaml

        meta = yaml.safe_load((profile / "profile.yaml").read_text(encoding="utf-8")) or {}
        assert meta.get("display_name") == "新实例"
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
        assert (profile / "skills" / "delegate-crew" / "SKILL.md").is_file()
        assert list((profile / "examples" / "own").glob("*.md"))
        assert (profile / "DEEP.md").is_file() and (profile / "WRITING.md").is_file()
        assert "深海" in (profile / "DEEP.md").read_text(encoding="utf-8")
        # Our first-meet seed, not an upstream English default.
        assert "还没有名字" in (profile / "first-meet" / "SOUL.md").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rebuild_after_reset_and_delete_uses_the_recipe():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        profile = home / "profiles" / "temp-bot"
        _reset_profile(home, profile)
        shutil.rmtree(profile)

        res = bot.rebuild("temp-bot", confirm=True)
        assert res["ok"], res
        soul = (profile / "SOUL.md").read_text(encoding="utf-8")
        assert "只做短文的写作者" in soul and "我刚醒来" not in soul
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
        assert (profile / "memories" / "MEMORY.md").is_file()
        assert "dryRun" in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert not (profile / "memories" / "USER.md").is_file()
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
