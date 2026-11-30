"""Phase 7: bot recipes, rebuild without old memory, capability packs.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_bot_builder_phase7.py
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

_spec = importlib.util.spec_from_file_location("zero_bot_builder", BUILDER_PATH)
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)


class FakeRunner:
    """Pretends to be the hermes CLI: profile create + config set."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.calls: list[list[str]] = []
        self.configs: dict[str, dict[str, str]] = {}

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
            self.configs.setdefault(profile, {})[key] = value
            directory = self.home / "profiles" / profile
            lines = ["plugins:", "  enabled: []", "delegation:"]
            for full, val in self.configs[profile].items():
                lines.append(f"  {full.split('.', 1)[1]}: {val}")
            (directory / "config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
            return ok
        return ok


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="zero-phase7-"))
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


def _blueprint(name="temp-bot", packs=None):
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
                "如果素材本身不成立，直接说，不要用文笔盖过去。"
            ),
        }],
        "acceptance": [
            "给一段两百字的素材，输出一条可以发的短文，不要超过三百字。",
            "素材前后矛盾时，先指出矛盾再问，不要自己选一个。",
        ],
        "memory": [],
        "examples": [],
        "packs": packs or [],
    }


def test_director_pack_is_complete():
    home = _home()
    try:
        bot = builder.BotBuilder(None, home=home)
        data, errors = bot._load_pack("director")
        assert data is not None, errors
        assert data["schema"] == builder.PACK_SCHEMA
        assert len(data["skills"]) == 9, data["skills"]
        expected = {
            "script-breakdown", "read-scene", "blocking", "character-assets",
            "scene-assets", "storyboard-doc", "shot-prompts", "continuity-bible",
            "director-review",
        }
        assert set(data["skills"]) == expected
        assert len(data.get("acceptance") or []) >= 6
        listed = bot.list_packs()
        assert [row["name"] for row in listed] == ["director"]
        assert listed[0]["installed_in"] == []
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_create_writes_recipe_delegation_and_generic_skill():
    home = _home()
    try:
        bot, _runner = _setup(home)
        res = bot.create(_blueprint(), confirm=True)
        assert res["ok"], res
        assert res["packs"] == []
        directory = home / "profiles" / "temp-bot"
        recipe_path = home / "bot-recipes" / "temp-bot.json"
        assert recipe_path.is_file()
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        assert recipe["schema"] == builder.RECIPE_SCHEMA
        assert recipe["blueprint"]["name"] == "temp-bot"
        assert recipe["packs"] == []
        assert (directory / "skills" / "delegate-crew" / "SKILL.md").is_file()
        for bucket in ("mistakes", "own", "external"):
            assert (directory / "examples" / bucket).is_dir()
        assert builder.read_delegation(directory) == {
            "max_concurrent_children": "4",
            "max_spawn_depth": "2",
            "orchestrator_enabled": "true",
        }
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_create_with_only_a_pack():
    home = _home()
    try:
        bot, _runner = _setup(home)
        blueprint = _blueprint("pack-bot")
        blueprint["skills"] = []
        blueprint["packs"] = ["director"]
        res = bot.create(blueprint, confirm=True)
        assert res["ok"], res
        directory = home / "profiles" / "pack-bot"
        assert (directory / "skills" / "script-breakdown" / "SKILL.md").is_file()
        assert (directory / "skills" / "delegate-crew" / "SKILL.md").is_file()
        recipe = json.loads((home / "bot-recipes" / "pack-bot.json").read_text(encoding="utf-8"))
        assert recipe["packs"] == ["director"]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rebuild_restores_bot_without_old_memory():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        directory = home / "profiles" / "temp-bot"
        soul = (directory / "SOUL.md").read_text(encoding="utf-8")
        (directory / "memories").mkdir(exist_ok=True)
        (directory / "memories" / "MEMORY.md").write_text("旧记忆：主人喜欢红色。\n", encoding="utf-8")
        (directory / "scratch-note.txt").write_text("会聊天时留下的东西\n", encoding="utf-8")

        preview = bot.rebuild("temp-bot")
        assert preview.get("dry_run") is True, preview
        assert (directory / "scratch-note.txt").is_file()

        res = bot.rebuild("temp-bot", confirm=True)
        assert res["ok"], res
        assert res["source"] == "recipe"
        assert res["backup"] and Path(res["backup"]).is_dir()
        assert (directory / "SOUL.md").read_text(encoding="utf-8") == soul
        assert (directory / "skills" / "trim" / "SKILL.md").is_file()
        assert not (directory / "scratch-note.txt").exists()
        mem = directory / "memories" / "MEMORY.md"
        assert not mem.is_file() or "旧记忆" not in mem.read_text(encoding="utf-8")
        recipe = json.loads((home / "bot-recipes" / "temp-bot.json").read_text(encoding="utf-8"))
        assert recipe.get("updated_at")
        assert builder.read_delegation(directory)["max_concurrent_children"] == "4"
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_director_pack_installs_into_another_bot():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint("ops-bot"), confirm=True)["ok"]
        directory = home / "profiles" / "ops-bot"
        soul = (directory / "SOUL.md").read_text(encoding="utf-8")

        preview = bot.install_pack("ops-bot", "director")
        assert preview.get("dry_run") is True, preview
        assert not (directory / "skills" / "read-scene").exists()

        res = bot.install_pack("ops-bot", "director", confirm=True)
        assert res["ok"], res
        for skill in ("script-breakdown", "read-scene", "blocking", "character-assets",
                      "scene-assets", "storyboard-doc", "shot-prompts",
                      "continuity-bible", "director-review"):
            assert (directory / "skills" / skill / "SKILL.md").is_file(), skill
        assert (directory / "skills" / "trim" / "SKILL.md").is_file()
        assert (directory / "SOUL.md").read_text(encoding="utf-8") == soul
        recipe = json.loads((home / "bot-recipes" / "ops-bot.json").read_text(encoding="utf-8"))
        assert recipe["packs"] == ["director"]
        acceptance = json.loads((directory / "acceptance.json").read_text(encoding="utf-8"))["acceptance"]
        assert len(acceptance) >= 8
        assert bot.list_packs()[0]["installed_in"] == ["ops-bot"]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rebuild_parks_profile_when_gateway_holds_files():
    home = _home()
    try:
        bot, runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        real_move = builder.shutil.move
        calls = {"n": 0}

        def flaky_move(src, dst):
            if "profiles" in str(src) and "backups" in str(dst):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise PermissionError("gateway holds the profile")
            return real_move(src, dst)

        builder.shutil.move = flaky_move
        try:
            res = bot.rebuild("temp-bot", confirm=True)
        finally:
            builder.shutil.move = real_move
        assert res["ok"], res
        assert any(cmd[1:3] == ["-p", "temp-bot"] and "gateway" in cmd and "stop" in cmd
                   for cmd in runner.calls), runner.calls
        assert (home / "profiles" / "temp-bot" / "SOUL.md").is_file()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rebuild_after_bot_was_deleted():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        shutil.rmtree(home / "profiles" / "temp-bot")
        res = bot.rebuild("temp-bot", confirm=True)
        assert res["ok"], res
        assert res["backup"] is None
        assert "从空记忆开始" in res["memory"]
        directory = home / "profiles" / "temp-bot"
        assert (directory / "SOUL.md").is_file()
        assert (directory / "skills" / "trim" / "SKILL.md").is_file()
        assert (directory / "skills" / "delegate-crew" / "SKILL.md").is_file()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_v1_recipe_falls_back_to_profile_snapshot():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        recipe_path = home / "bot-recipes" / "temp-bot.json"
        recipe_path.write_text(json.dumps({
            "schema": "hermes-zero.bot-recipe/1",
            "name": "temp-bot",
            "identity": {"soul": "old"},
            "skills": ["skills/trim"],
        }, ensure_ascii=False), encoding="utf-8")
        res = bot.rebuild("temp-bot", confirm=True)
        assert res["ok"], res
        assert res["source"] == "snapshot", res
        upgraded = json.loads(recipe_path.read_text(encoding="utf-8"))
        assert upgraded["schema"] == builder.RECIPE_SCHEMA
        assert upgraded["blueprint"]["name"] == "temp-bot"
        assert any(skill["name"] == "trim" for skill in upgraded["blueprint"]["skills"])
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rebuild_restores_backup_when_materialize_fails():
    home = _home()
    try:
        bot, _runner = _setup(home)
        assert bot.create(_blueprint(), confirm=True)["ok"]
        directory = home / "profiles" / "temp-bot"
        (directory / "scratch-note.txt").write_text("原来的东西\n", encoding="utf-8")

        def boom(*_args, **_kwargs):
            raise RuntimeError("write failed")

        original = bot._materialize
        bot._materialize = boom
        try:
            res = bot.rebuild("temp-bot", confirm=True)
        finally:
            bot._materialize = original
        assert res["ok"] is False and res.get("restored") is True, res
        assert (directory / "scratch-note.txt").is_file()
        assert (directory / "SOUL.md").is_file()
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
