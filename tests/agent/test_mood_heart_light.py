"""双层情绪、心光、活跃潜层加分的回归测试。"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path

import pytest

from agent import heart_light, mood


@pytest.fixture
def tmp_path(tmp_path_factory):
    """Zero-only layers live on profiles/zero; keep each case on a zero home."""
    home = tmp_path_factory.mktemp("zero") / "profiles" / "zero"
    home.mkdir(parents=True)
    return home


def test_correction_lowers_mood_and_it_decays(tmp_path):
    t0 = 1_800_000_000.0
    state = mood.record_turn(tmp_path, "不对，又错了", now=t0)
    assert state is not None
    # The scale is 0-10 with a neutral 5.0: a correction drops below it.
    assert state["valence"] < 5.0
    later = mood.current(tmp_path, now=t0 + 6 * 3600)
    # Half-life 6h on the base layer pulls it back toward the default temperament.
    assert later["valence"] > state["valence"]
    assert (tmp_path / "memories" / "mood.json").is_file()


def test_test_mode_does_not_write_mood(tmp_path):
    assert mood.record_turn(tmp_path, "[测试] 不对") is None
    assert not (tmp_path / "memories" / "mood.json").exists()


def test_praise_lifts_mood(tmp_path):
    state = mood.record_turn(tmp_path, "谢谢，辛苦了", now=1_800_000_000.0)
    assert state is not None and state["valence"] > 0.2


def test_heart_light_accumulates_and_lights_up(tmp_path):
    (tmp_path / "memories").mkdir(parents=True)
    soon = (date.today() + timedelta(days=1)).isoformat()
    (tmp_path / "memories" / "MEMORY.md").write_text(
        f"- 学校 AI 论坛 {soon} <!-- mem kind=event -->\n§\n- 主人住在深圳 <!-- mem kind=place -->\n",
        encoding="utf-8")
    # One small threat (0.5) is below the enter threshold; repeated signals accumulate.
    heart_light.update(tmp_path, query="密码好像失效了，截止日期快到了", now=1_800_000_000.0)
    entered = heart_light.update(tmp_path, query="密码还是失效，截止日期快到了", now=1_800_000_000.0 + 60)
    names = {item["name"] for item in entered}
    assert "goal" in names and "threat" in names
    text = heart_light.describe(tmp_path, now=1_800_000_000.0)
    assert text.startswith("心光照到：")
    assert heart_light.probe(tmp_path, now=1_800_000_000.0)


def test_heart_light_stays_silent_without_signals(tmp_path):
    (tmp_path / "memories").mkdir(parents=True)
    entered = heart_light.update(tmp_path, query="今天天气怎么样", now=1_800_000_000.0)
    assert entered == []
    assert heart_light.describe(tmp_path, now=1_800_000_000.0) == ""
    assert heart_light.probe(tmp_path, now=1_800_000_000.0) == ""


def test_heart_light_state_survives_reload(tmp_path):
    (tmp_path / "memories").mkdir(parents=True)
    heart_light.update(tmp_path, query="不对，为什么发布失败", now=1_800_000_000.0)
    state = json.loads((tmp_path / "memories" / "heart_light.json").read_text(encoding="utf-8"))
    assert state["signals"]


def test_recall_boost_logs_entity_and_emotion(tmp_path, caplog):
    from agent.memory_index import MemoryIndex

    memories = tmp_path / "memories"
    memories.mkdir(parents=True)
    (memories / "MEMORY.md").write_text(
        "- 下周三学校有 AI 论坛 <!-- mem kind=event emo=-0.8 t=2026-12-08 -->\n§\n"
        "- 主人叫小林 <!-- mem kind=person -->\n",
        encoding="utf-8")
    index = MemoryIndex(memories)
    assert index.ensure()
    with caplog.at_level(logging.INFO, logger="agent.memory_index"):
        hits = index.recall("论坛 小林")
    assert hits
    assert any("[recall-boost]" in record.message for record in caplog.records)


def test_named_profile_gets_no_mood_or_heart_light(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "director"
    (home / "memories").mkdir(parents=True)
    (home / "config.yaml").write_text("", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))

    assert mood.record_turn(None, "不对，又错了") is None
    assert not (home / "memories" / "mood.json").exists()
    assert heart_light.update(None, query="不对，为什么发布失败") == []
    assert not (home / "memories" / "heart_light.json").exists()
    assert mood.describe(None) == ""
    assert mood.emo_value(None) is None
    assert heart_light.describe(None) == "" and heart_light.probe(None) == ""


def test_emotion_boost_is_zero_only(tmp_path, caplog):
    from agent.memory_index import MemoryIndex

    memories = tmp_path / "profiles" / "director" / "memories"
    memories.mkdir(parents=True)
    (memories.parent / "config.yaml").write_text("", encoding="utf-8")
    (memories / "MEMORY.md").write_text(
        "- 学校 AI 论坛 <!-- mem kind=event emo=-0.8 -->\n", encoding="utf-8")
    index = MemoryIndex(memories)
    assert index.ensure()
    with caplog.at_level(logging.INFO, logger="agent.memory_index"):
        index.recall("论坛")
    assert not any("emotion=1" in record.message for record in caplog.records)


def test_cron_wrapper_is_not_a_stimulus(tmp_path):
    (tmp_path / "memories").mkdir(parents=True)
    cron_prompt = ("[IMPORTANT: You are running as a scheduled cron job. DELIVERY: Your final "
                   "response will be automatically delivered to the user — do NOT use send_message. "
                   "SILENT: If there is genuinely nothing new to report, respond with exactly \"[SILENT]\".")
    assert mood.record_turn(tmp_path, cron_prompt) is None
    entered = heart_light.update(tmp_path, query=cron_prompt, recall_hits=2, now=1_800_000_000.0)
    assert not {"salience", "memory", "threat"} & {item["name"] for item in entered}


def test_disk_pressure_lights_body(tmp_path, monkeypatch):
    import types

    (tmp_path / "memories").mkdir(parents=True)
    monkeypatch.setattr(heart_light.shutil, "disk_usage",
                        lambda _path: types.SimpleNamespace(total=100, used=91, free=9))
    entered = heart_light.update(tmp_path, query="今天天气不错", now=1_800_000_000.0)
    assert "body" in {item["name"] for item in entered}
    assert "body" in heart_light.probe(tmp_path, now=1_800_000_000.0)


def test_internal_review_prompt_is_not_a_stimulus(tmp_path):
    (tmp_path / "memories").mkdir(parents=True)
    review = "Review the conversation above and consider saving to memory or growth if appropriate."
    assert mood.record_turn(tmp_path, review) is None
    entered = []
    for index in range(4):
        entered = heart_light.update(tmp_path, query=review, recall_hits=3, now=1_800_000_000.0 + index)
    # Disk pressure (body) is a real state; the review prompt itself must add nothing.
    assert not {"salience", "memory", "threat"} & {item["name"] for item in entered}
    probe = heart_light.probe(tmp_path, now=1_800_000_000.0)
    assert "salience" not in probe and "memory" not in probe


def test_person_and_place_are_known_kinds():
    from agent.memory_index import _KIND_WEIGHT, entry_kind

    assert entry_kind("主人叫小林 <!-- mem kind=person -->") == "person"
    assert entry_kind("常驻深圳 <!-- mem kind=place -->") == "place"
    assert "person" in _KIND_WEIGHT and "place" in _KIND_WEIGHT
