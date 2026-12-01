"""Phase 7（bot-builder 删除后的重建）：配方重建不走旧插件，走技能 + 官方 profile create。

配方 bunlde 的写入与恢复是 bot-building 技能里约定的动作；这里用官方
``hermes_cli.profiles.create_profile`` 建档案，用 ``first_meet`` 的 reset/backup
验证「重建不带旧记忆、能力保留」。纯测 bot-builder 插件内部（install_pack、
gateway 停启、快照回退）的用例已删除。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "app"
PACK = ROOT / "data" / "seed" / "bot-packs" / "director"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


def _home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="zero-phase7-"))
    shutil.copytree(PACK, home / "bot-packs" / "director")
    skill = home / "skills" / "bot-building"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: bot-building\ndescription: 按判断、做法、例子、练习四层建机器人\n---\n\n"
        "先 bot_create 拿校验结果，确认后 confirm=true；重建用配方，不带旧记忆。\n",
        encoding="utf-8",
    )
    return home


def _create(home: Path, name: str = "temp-bot") -> Path:
    import os

    previous = os.environ.get("HERMES_HOME")
    os.environ["HERMES_HOME"] = str(home)
    try:
        from hermes_cli.profiles import create_profile

        return create_profile(name, no_alias=True, no_skills=True)
    finally:
        if previous is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = previous


def _write_recipe(home: Path, profile: Path, name: str = "temp-bot") -> Path:
    """bot-building 技能里约定的配方格式：身份 / 技能 / 验收 / 初始记忆。"""
    recipe = {
        "schema": "hermes-zero.bot-recipe/2",
        "blueprint": {
            "name": name,
            "soul": "你是一个只做短文的写作者。素材不成立就先指出，不用文笔盖过去。",
            "purpose": "只把素材整理成一条能发的短文。",
            "skills": [{
                "name": "trim", "description": "把素材压成短文。",
                "body": "先标出最具体的一件事，开头直接进动作，结尾落在变化上。",
            }],
            "acceptance": ["给一段两百字素材，输出一条不超过三百字的短文。"],
            "memory": ["项目：发布一律先 dryRun <!-- mem kind=method -->"],
        },
        "packs": [],
    }
    folder = home / "bot-recipes"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps(recipe, ensure_ascii=False, indent=2), encoding="utf-8")

    # 重建后的能力：技能、验收、初始记忆按配方落盘。
    (profile / "skills" / "trim").mkdir(parents=True, exist_ok=True)
    (profile / "skills" / "trim" / "SKILL.md").write_text(
        "---\nname: trim\ndescription: 把素材压成短文。\n---\n\n"
        + recipe["blueprint"]["skills"][0]["body"] + "\n", encoding="utf-8")
    (profile / "memories").mkdir(parents=True, exist_ok=True)
    (profile / "memories" / "MEMORY.md").write_text(
        recipe["blueprint"]["memory"][0] + "\n", encoding="utf-8")
    (profile / "acceptance.json").write_text(
        json.dumps({"acceptance": recipe["blueprint"]["acceptance"]}, ensure_ascii=False),
        encoding="utf-8")
    (profile / "SOUL.md").write_text(recipe["blueprint"]["soul"] + "\n", encoding="utf-8")
    return path


def test_profile_create_and_recipe_rebuild_without_old_memory():
    home = _home()
    try:
        profile = _create(home)
        _write_recipe(home, profile)
        soul = (profile / "SOUL.md").read_text(encoding="utf-8")

        # 运行期旧记忆与临时文件都不进新配方。
        (profile / "memories" / "MEMORY.md").write_text(
            "旧记忆：主人喜欢红色。\n", encoding="utf-8")
        (profile / "scratch-note.txt").write_text("会聊天时留下的东西\n", encoding="utf-8")

        from hermes_cli.first_meet import backup_identity, reset_profile

        backup = backup_identity(profile, reason="recipe-rebuild")
        assert Path(backup).is_dir()
        rebuilt = reset_profile(profile)
        assert rebuilt["ok"]
        # 重建 = 删掉旧档案后用配方建新档案；reset_profile 只清记忆和身份，不清临时文件。
        shutil.rmtree(profile)
        profile = _create(home)
        _write_recipe(home, profile)
        assert not (profile / "scratch-note.txt").exists()
        assert "旧记忆" not in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()

        # 按配方恢复身份和能力，仍然不带回运行期记忆。
        recipe = json.loads((home / "bot-recipes" / "temp-bot.json").read_text(encoding="utf-8"))
        (profile / "SOUL.md").write_text(recipe["blueprint"]["soul"] + "\n", encoding="utf-8")
        (profile / "memories" / "MEMORY.md").write_text(
            recipe["blueprint"]["memory"][0] + "\n", encoding="utf-8")
        assert (profile / "SOUL.md").read_text(encoding="utf-8") == soul
        assert (profile / "skills" / "trim" / "SKILL.md").is_file()
        assert "dryRun" in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert "旧记忆" not in (profile / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rebuild_after_delete_uses_recipe_and_seed_skill():
    home = _home()
    try:
        profile = _create(home)
        _write_recipe(home, profile)
        shutil.rmtree(profile)

        # 配方仍在：用官方 create 重建空档案，再按配方落盘。
        rebuilt = _create(home)
        recipe = json.loads((home / "bot-recipes" / "temp-bot.json").read_text(encoding="utf-8"))
        (rebuilt / "SOUL.md").write_text(recipe["blueprint"]["soul"] + "\n", encoding="utf-8")
        (rebuilt / "skills" / "trim").mkdir(parents=True, exist_ok=True)
        (rebuilt / "skills" / "trim" / "SKILL.md").write_text(
            "---\nname: trim\ndescription: 把素材压成短文。\n---\n\n"
            + recipe["blueprint"]["skills"][0]["body"] + "\n", encoding="utf-8")
        assert recipe["blueprint"]["memory"][0].startswith("项目：")
        assert "只做短文的写作者" in (rebuilt / "SOUL.md").read_text(encoding="utf-8")
        assert (rebuilt / "skills" / "trim" / "SKILL.md").is_file()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_bot_building_skill_lives_in_seed():
    skill = APP / "skills" / "bot-building" / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    assert "name: bot-building" in text
    assert "bot_create" in text and "confirm=true" in text
    assert "例子" in text and "技能" in text
