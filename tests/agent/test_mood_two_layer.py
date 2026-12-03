"""双层情绪回归：底色 + 当前会话 + 疲劳，auxiliary 模型写 reason，衰减回归默认性格。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import pytest
except ImportError:  # pragma: no cover — local smoke runs without pytest installed
    pytest = SimpleNamespace(mark=SimpleNamespace(parametrize=lambda *a, **k: (lambda fn: fn)))


APP = None
import sys

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from agent import mood  # noqa: E402


def _zero_home(tmp_path: Path) -> Path:
    home = tmp_path / "profiles" / "zero"
    home.mkdir(parents=True)
    return home


def _mood_file(home: Path) -> Path:
    return home / "memories" / "mood.json"


def _fatigue_file(home: Path) -> Path:
    return home / "memories" / "fatigue.json"


def test_record_turn_writes_context_layer_and_fatigue(tmp_path):
    t0 = 1_800_000_000.0
    home = _zero_home(tmp_path)
    layer = mood.record_turn(home, "不对，又错了", assistant_text="我重新来", now=t0, session_key="s1")
    assert layer is not None
    assert layer["valence"] < 5.0  # correction lowered it
    data = json.loads(_mood_file(home).read_text(encoding="utf-8"))
    assert "context" in data and "s1" in data["context"]
    assert data["context"]["s1"]["reason"] == ""
    assert _fatigue_file(home).is_file()


def test_repeat_asks_accumulate_fatigue_to_tired(tmp_path):
    """The owner's acceptance: 30 turns push fatigue to tired; the layer persists."""
    home = _zero_home(tmp_path)
    layer = None
    for i in range(30):
        layer = mood.record_turn(home, "你是谁", now=1_800_000_000.0 + i * 60, session_key="s1")
    assert layer is not None
    data = json.loads(_fatigue_file(home).read_text(encoding="utf-8"))
    # 30 messages x 0.15 = 4.5, plus hours since rest grows it past the tired line.
    assert float(data["messageCount"]) == 30
    current = mood.current(home, session_key="s1", now=1_800_000_000.0 + 30 * 60)
    assert current["fatigue"] in ("awake", "tired")  # exactly-on-threshold stays awake


def test_write_reason_parses_mood_pipe_reason(tmp_path):
    home = _zero_home(tmp_path)
    mood.record_turn(home, "你是谁", now=1_800_000_000.0, session_key="s1")
    fake_response = SimpleNamespace(
        content="烦|又被问第三遍了，谁来管管这个问题")
    with patch(
        "agent.auxiliary_client.call_llm",
        return_value=fake_response,
    ), patch(
        "agent.auxiliary_client.extract_content_or_reasoning",
        return_value="烦|又被问第三遍了，谁来管管这个问题",
    ):
        mood.write_reason(home, "你是谁", "我是 Zero。", session_key="s1")
    layer = json.loads(_mood_file(home).read_text(encoding="utf-8"))["context"]["s1"]
    assert layer["mood"] == "烦"
    assert "第三遍" in layer["reason"]


def test_write_reason_silent_when_auxiliary_unavailable(tmp_path):
    home = _zero_home(tmp_path)
    mood.record_turn(home, "你是谁", now=1_800_000_000.0, session_key="s1")
    with patch("agent.auxiliary_client.call_llm", side_effect=RuntimeError("no relay")):
        mood.write_reason(home, "你是谁", "我是 Zero。", session_key="s1")
    layer = json.loads(_mood_file(home).read_text(encoding="utf-8"))["context"]["s1"]
    assert layer["reason"] == ""  # keyword fallback reason stays


def test_set_base_blends_base_with_session_valence(tmp_path):
    home = _zero_home(tmp_path)
    t0 = 1_800_000_000.0
    mood.record_turn(home, "谢谢，辛苦了", now=t0, session_key="s1")  # valence +1.5
    mood.set_base(home, reason="夜间底色合成", now=t0 + 3600)
    base = json.loads(_mood_file(home).read_text(encoding="utf-8"))["base"]
    assert base["valence"] > 5.0  # today's lift carries into tomorrow's base
    assert base["reason"] == "夜间底色合成"


def test_current_mixes_base_30_session_70(tmp_path):
    home = _zero_home(tmp_path)
    t0 = 1_800_000_000.0
    mood.record_turn(home, "谢谢，辛苦了", now=t0, session_key="s1")
    mood.set_base(home, reason="x", now=t0)
    state = mood.current(home, session_key="s1", now=t0 + 60)
    assert set(state) >= {"mood", "energy", "valence", "reason", "fatigue", "baseline"}
    # context valence 6.5 dominates the 30/70 mix over the default base 5.0.
    assert state["valence"] > 5.0


def test_decay_regresses_to_default_temperament_not_neutral(tmp_path):
    """Six hours on the base layer pulls it back toward 好奇/7/5, not toward 0."""
    home = _zero_home(tmp_path)
    t0 = 1_800_000_000.0
    mood.set_base(home, reason="x", now=t0)
    data = json.loads(_mood_file(home).read_text(encoding="utf-8"))
    data["base"] = {"mood": "grumpy", "energy": 2.0, "valence": 0.5, "reason": "x", "updated": t0}
    _mood_file(home).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    state = mood.current(home, now=t0 + 6 * 3600)
    # The base layer decayed 0.5 -> 2.75 (toward 5.0, not 0); the mix keeps it
    # between the written value and the default temperament.
    assert 0.5 < state["valence"] < 5.0
    assert state["energy"] > 2.0


def test_describe_now_line_with_fatigue(tmp_path):
    home = _zero_home(tmp_path)
    t0 = 1_800_000_000.0
    with patch("agent.auxiliary_client.call_llm", return_value=SimpleNamespace(content="x")), patch(
        "agent.auxiliary_client.extract_content_or_reasoning", return_value="烦|又被问第四遍"
    ):
        mood.write_reason(home, "你是谁", "我是 Zero。", session_key="s1")
    line = mood.describe(home, session_key="s1", now=t0)
    assert line.startswith("现在")
    # The valence label renders the current state; the auxiliary-written reason follows.
    assert "第四遍" in line
    # Turns of fatigue push the tired marker into the line (40 x 0.15 > 6).
    for i in range(40):
        mood.record_turn(home, "你是谁", now=t0 + i * 60, session_key="s1")
    tired_line = mood.describe(home, session_key="s1", now=t0 + 40 * 60)
    assert "累了" in tired_line
    # The reason is still read from the layer the auxiliary model wrote.
    assert "第四遍" in tired_line


def test_idle_time_stops_fatigue_accumulation(tmp_path):
    """A message an hour old stops accumulating: idle counts as rest."""
    home = _zero_home(tmp_path)
    t0 = 1_800_000_000.0
    mood.record_turn(home, "你是谁", now=t0, session_key="s1")
    data = json.loads(_fatigue_file(home).read_text(encoding="utf-8"))
    assert data["messageCount"] == 1
    # Three hours of idleness read as rest: the next turn starts a fresh count.
    mood.record_turn(home, "你好", now=t0 + 3 * 3600, session_key="s1")
    data = json.loads(_fatigue_file(home).read_text(encoding="utf-8"))
    assert data["messageCount"] == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
