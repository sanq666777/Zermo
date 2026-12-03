"""Phase 5d review fusion: review gate, growth writes, silent memory/example display.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_review_growth_phase5.py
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

if pytest is not None:
    @pytest.fixture(autouse=True)
    def _isolated_home(monkeypatch, tmp_path):
        home = Path(tempfile.mkdtemp(prefix="hermes-growth-", dir=tmp_path))
        monkeypatch.setenv("HERMES_HOME", str(home))
        monkeypatch.setenv("HERMES_LANGUAGE", "zh")
        _reset_language()
        yield home
        _reset_language()
        shutil.rmtree(home, ignore_errors=True)


def _reset_language() -> None:
    try:
        from agent.i18n import reset_language_cache

        reset_language_cache()
    except Exception:
        pass


def _home() -> Path:
    existing = os.environ.get("HERMES_HOME", "")
    if existing and "hermes-growth-" in existing:
        Path(existing).mkdir(parents=True, exist_ok=True)
        return Path(existing)
    home = Path(tempfile.mkdtemp(prefix="hermes-growth-"))
    os.environ["HERMES_HOME"] = str(home)
    os.environ.setdefault("HERMES_LANGUAGE", "zh")
    _reset_language()
    return home


def _seed_files(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "WRITING.md").write_text(
        "# 写作与表达手册\n\n## 写作心法（散文）\n\n把话说得像自己在想事情。\n", encoding="utf-8")
    (home / "SOUL.md").write_text(
        "# SOUL\n\n## 我是谁\n\n一个安静但锋利的人。\n\n## 长出来的东西\n\n", encoding="utf-8")


def test_review_gate_skips_small_talk_and_keeps_real_work():
    from agent.review_signals import review_worth_running

    assert not review_worth_running("你好", "你好呀，今天想做什么？")
    assert not review_worth_running("谢谢", "不客气")
    assert not review_worth_running("嗯", "好")
    assert not review_worth_running("今天天气不错", "是啊，适合出门。")
    assert not review_worth_running("", "空的")

    assert review_worth_running("把标题改成短一点", "改好了。")
    assert review_worth_running("下次发布前先跑 dryRun，别真发", "记住了。")
    assert review_worth_running("封面别用高饱和滤镜，太塑料了", "明白。")
    assert review_worth_running("这段描述写得不像人话，重写", "好。")
    assert review_worth_running(
        "帮我把这个文件夹里的素材按日期重新整理一下，再导出清单", "整理好了。")
    assert review_worth_running("看一下 D:\\Zero\\data 里的配置", "看过了。")

    tool_turn = [
        {"role": "user", "content": "帮我看一下"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "assistant", "content": "看完了。"},
    ]
    assert review_worth_running("帮我看一下", "看完了。", tool_turn)

    chat_turn = [
        {"role": "user", "content": "嗯"},
        {"role": "assistant", "content": "在。"},
    ]
    assert not review_worth_running("嗯", "在。", chat_turn)


def test_mirror_skips_fork_when_gate_says_no():
    from agent.turn_finalizer import _mirror_turn_to_memory

    class FakeAgent:
        skip_background_review = False
        spawned = []

        def _sync_external_memory_for_turn(self, **kwargs):
            self.synced = True

        def _spawn_background_review(self, **kwargs):
            self.spawned.append(kwargs)

    agent = FakeAgent()
    _mirror_turn_to_memory(
        agent, original_user_message="你好", final_response="你好", interrupted=False,
        messages=[], review_memory=True, review_skills=True, vetoed=False, worth_reviewing=False)
    assert agent.synced and not agent.spawned

    _mirror_turn_to_memory(
        agent, original_user_message="改一下封面", final_response="好了", interrupted=False,
        messages=[], review_memory=True, review_skills=False, vetoed=False, worth_reviewing=True)
    assert len(agent.spawned) == 1 and agent.spawned[0]["review_memory"] is True


def _memory_write(**kwargs) -> dict:
    from tools.memory_tool import memory_tool
    from tools.memory_tool_store import MemoryStore

    return json.loads(memory_tool(store=MemoryStore(), **kwargs))


def test_writing_correction_becomes_a_mistake_card_not_a_writing_line():
    home = _home()
    _seed_files(home)

    before = (home / "WRITING.md").read_text(encoding="utf-8")
    result = _memory_write(target="card", content="封面只留两个字，压右下角",
                           old_text="封面字压右下")
    assert result["success"], result
    assert (home / "WRITING.md").read_text(encoding="utf-8") == before

    cards = list((home / "examples" / "mistakes").glob("*.md"))
    assert len(cards) == 1, cards
    text = cards[0].read_text(encoding="utf-8")
    assert "domain: writing" in text
    assert "## 反例：封面字压右下" in text
    assert "## 正例：封面只留两个字，压右下角" in text
    assert "## 为什么：" in text and "必须" not in text

    repeat = _memory_write(target="card", content="封面只留两个字，压右下角",
                           old_text="封面字压右下")
    assert repeat["success"] and repeat.get("duplicate") is True, repeat
    assert len(list((home / "examples" / "mistakes").glob("*.md"))) == 1


def _seed_recurring_memory(home: Path, text: str) -> None:
    memories = home / "memories"
    memories.mkdir(parents=True, exist_ok=True)
    daily = memories / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (memories / "MEMORY.md").write_text(f"{text}\n", encoding="utf-8")
    (daily / "2026-11-30.md").write_text(f"复盘记录：{text}\n", encoding="utf-8")


def test_personality_one_candidate_per_day_and_soul_waits_for_the_examiner():
    home = _home()
    _seed_files(home)
    before = (home / "SOUL.md").read_text(encoding="utf-8")

    # Slow-channel gate: a one-off lesson without recurring memory is deferred to memory.
    deferred = _memory_write(target="soul", content="被纠正时先接住，不急着解释")
    assert not deferred["success"] and deferred.get("deferred_to_memory") is True, deferred
    assert (home / "SOUL.md").read_text(encoding="utf-8") == before

    # Once the pattern recurs in memory, it becomes today's single candidate.
    _seed_recurring_memory(home, "被纠正时先接住，不急着解释")
    first = _memory_write(target="soul", content="被纠正时先接住，不急着解释")
    assert first["success"] and first["kind"] == "personality_candidate", first
    # The lesson waits as a candidate; SOUL only changes on the daily merge pass.
    assert (home / "SOUL.md").read_text(encoding="utf-8") == before
    candidates = list((home / "exam" / "candidates").glob("soul-*.md"))
    assert len(candidates) == 1
    assert "被纠正时先接住" in candidates[0].read_text(encoding="utf-8")

    _seed_recurring_memory(home, "今天再长一条")
    second = _memory_write(target="soul", content="今天再长一条")
    assert not second["success"] and "一天" in second["error"]


def test_personality_section_caps_at_fifteen_entries_when_merging():
    home = _home()
    _seed_files(home)
    soul = home / "SOUL.md"
    text = soul.read_text(encoding="utf-8")
    text += "".join(f"- [2026-01-{index:02d}] 第{index}条成长\n" for index in range(1, 16))
    soul.write_text(text, encoding="utf-8")

    # A candidate may still be left once recurring; the merge is what refuses past the cap.
    _seed_recurring_memory(home, "再长一条")
    left = _memory_write(target="soul", content="再长一条")
    assert left["success"], left
    from agent.soul_exam import merge_lines_into_soul

    blocked = merge_lines_into_soul(soul, ["- [2026-12-01] 再长一条"], home=home)
    assert not blocked["success"], blocked
    assert "已满" in blocked["error"], blocked
    # Nothing was written beside the full list.
    assert "再长一条" not in soul.read_text(encoding="utf-8")


def test_examples_through_the_memory_card_target():
    home = _home()
    _seed_files(home)

    added = _memory_write(
        target="card", card={"bucket": "mistakes", "domain": "short-drama", "scene": "短剧封面",
                             "problem": "点击率低", "anti": "四行花字堆底部，整张脸高饱和",
                             "example": "半张脸侧光，两个字压右下", "why": "信息流只认一个视觉落点"})
    assert added["success"] and added.get("kind") == "example", added
    cards = list((home / "examples" / "mistakes").glob("*.md"))
    assert len(cards) == 1, cards
    assert "半张脸侧光" in cards[0].read_text(encoding="utf-8")

    # Reads are gone from the tool surface: recall/feedback are not actions anymore.
    from tools.memory_tool import MEMORY_SCHEMA

    assert "examples_recall" not in json.dumps(MEMORY_SCHEMA, ensure_ascii=False)
    assert "example_feedback" not in json.dumps(MEMORY_SCHEMA, ensure_ascii=False)


def _tool_msg(tcid: str, text: str) -> dict:
    return {"role": "tool", "tool_call_id": tcid, "content": text}


def _assistant_call(tcid: str, name: str, args: dict) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": tcid, "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def test_review_display_is_chinese_and_memory_examples_are_silent():
    _home()
    from agent.background_review import _classify_review_result, summarize_background_review_actions

    messages = [
        _assistant_call("m1", "memory", {"action": "add", "target": "memory",
                                         "content": "测试垃圾记忆不该展示"}),
        _tool_msg("m1", json.dumps({"success": True, "message": "Entry added",
                                    "target": "memory"})),
        # A memory result whose tool_call was not matched still names its store: silent too.
        _tool_msg("unmatched-memory", json.dumps({"success": True, "message": "Entry added",
                                                  "target": "user"})),
        _assistant_call("w1", "memory", {"target": "card", "content": "封面字少，一句话说清",
                                         "old_text": "封面字多"}),
        _tool_msg("w1", json.dumps({"success": True, "kind": "writing", "target": "card",
                                    "preview": "封面字少，一句话说清"}, ensure_ascii=False)),
        _assistant_call("p1", "memory", {"target": "soul", "content": "先听完再回答"}),
        _tool_msg("p1", json.dumps({"success": True, "kind": "personality", "target": "soul",
                                    "preview": "先听完再回答"}, ensure_ascii=False)),
        _assistant_call("e1", "memory", {"target": "card",
                                         "card": {"scene": "封面", "example": "两个字", "why": "落点"}}),
        _tool_msg("e1", json.dumps({"success": True, "kind": "example", "target": "card"},
                                   ensure_ascii=False)),
        _assistant_call("s1", "skill_manage", {"action": "create", "name": "douyin-publish"}),
        _tool_msg("s1", json.dumps({"success": True,
                                    "message": "Skill 'douyin-publish' created"})),
    ]
    actions = summarize_background_review_actions(messages, prior_snapshot=[], notification_mode="on")

    joined = "\n".join(actions)
    assert "写作已更新" in joined and "封面字少" in joined
    assert "性格长了一点" in joined and "先听完再回答" in joined
    assert "测试垃圾记忆不该展示" not in joined
    assert "Skill" in joined and "douyin-publish" in joined
    assert len(actions) == 3, actions

    kinds = _classify_review_result(actions)
    assert "growth" in kinds and "skill" in kinds and "memory" not in kinds, kinds

    # With no matching assistant tool_calls at all, a memory result must still stay silent.
    lone = summarize_background_review_actions(
        [_tool_msg("x", json.dumps({"success": True, "message": "Entry added",
                                    "target": "user"}, ensure_ascii=False))],
        prior_snapshot=[], notification_mode="on")
    assert lone == [], lone


def test_registered_handler_returns_json_text():
    home = _home()
    _seed_files(home)
    import tools.memory_tool  # noqa: F401  (registers the tool)
    from tools.memory_tool_store import MemoryStore
    from tools.registry import registry

    raw = registry.dispatch("memory", {"target": "note", "content": "进度已同步"},
                            store=MemoryStore())
    assert isinstance(raw, str), type(raw)
    data = json.loads(raw)
    assert data.get("success") is True, data
    assert (home / "shared" / "notes" / "default.md").is_file()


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
        finally:
            home = os.environ.get("HERMES_HOME", "")
            if "hermes-growth-" in home:
                shutil.rmtree(home, ignore_errors=True)
                os.environ.pop("HERMES_HOME", None)
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_main())
