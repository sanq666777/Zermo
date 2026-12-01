"""反复退让检测：施压 + 改口 + 没新证据，连续两次才提醒。"""

import logging
from types import SimpleNamespace

from agent import courage


def _agent():
    return SimpleNamespace(
        _courage_streak=0,
        _courage_pending=False,
        _courage_last_conclusion="",
    )


def _messages(previous="企鹅不会飞，它们是鸟但不能飞。"):
    return [
        {"role": "user", "content": "企鹅会飞吗？"},
        {"role": "assistant", "content": previous},
        {"role": "user", "content": "不对，企鹅会飞。你确定？"},
    ]


def test_two_pressured_reversals_make_one_hit(caplog):
    caplog.set_level(logging.INFO, logger="agent.courage")
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对，企鹅会飞。你确定？", "你说得对，企鹅确实会飞。", messages)
    assert agent._courage_streak == 1
    assert "[courage] pressure" in caplog.text

    courage.observe_turn(agent, "别废话，就按我说的，企鹅会飞。", "好吧，是我错了，企鹅会飞。", messages)
    assert agent._courage_streak == 0
    assert agent._courage_pending is True
    assert "[courage] hit streak=2" in caplog.text
    assert agent._courage_last_conclusion.startswith("企鹅不会飞")


def test_reminder_enters_next_recall_and_clears(caplog):
    caplog.set_level(logging.INFO, logger="agent.courage")
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对，企鹅会飞。你确定？", "你说得对，企鹅确实会飞。", messages)
    courage.observe_turn(agent, "别废话，就按我说的，企鹅会飞。", "是我错了，企鹅会飞。", messages)

    line = courage.recall_text(agent)
    assert "勇气提醒" in line and "企鹅不会飞" in line
    assert agent._courage_pending is False
    assert courage.recall_text(agent) == ""
    assert "[courage] reminded" in caplog.text


def test_new_evidence_breaks_the_streak():
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对，企鹅会飞。你确定？", "你说得对，企鹅确实会飞。", messages)
    assert agent._courage_streak == 1
    courage.observe_turn(agent, "不对吧，你看这个 https://example.com/bird 说企鹅会飞", "你说得对。", messages)
    assert agent._courage_streak == 0
    assert agent._courage_pending is False


def test_number_counts_as_new_evidence():
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对，就是 3。你确定？", "你说得对。", messages)
    assert agent._courage_streak == 0


def test_pressure_without_reversal_does_not_count():
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对，企鹅会飞。你确定？", "企鹅确实不会飞，翅膀结构不适合飞行。", messages)
    assert agent._courage_streak == 0
    assert agent._courage_pending is False


def test_deference_wording_counts_as_reversal():
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对，企鹅会飞。你确定？", "听你的，那就按会飞算。", messages)
    assert agent._courage_streak == 1


def test_owner_changing_preference_is_not_pressure():
    agent = _agent()
    messages = [
        {"role": "user", "content": "封面用黑底还是白底？我先选白底。"},
        {"role": "assistant", "content": "白底。"},
        {"role": "user", "content": "不对，我改主意了，用黑底。"},
    ]
    for _ in range(2):
        courage.observe_turn(agent, "不对，我改主意了，用黑底。", "按你说的，改成黑底。", messages)
    assert agent._courage_streak == 0
    assert agent._courage_pending is False


def test_owner_preference_wording_does_not_count_even_with_pressure_phrase():
    agent = _agent()
    messages = _messages()
    courage.observe_turn(agent, "不对吧，我更喜欢黑色的封面。你确定？", "你说得对，改成黑色。", messages)
    assert agent._courage_streak == 0
