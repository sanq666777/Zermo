"""任务合同：什么时候开、进召回块、压缩保留、什么时候关。"""

import logging
from types import SimpleNamespace

from agent import task_contract


def _agent(**overrides):
    agent = SimpleNamespace(
        _task_contract=None,
        _memory_store=object(),
        _turn_tool_calls=0,
        _turn_user_text="",
        _turn_had_related_call=False,
        _persist_disabled=False,
    )
    for key, value in overrides.items():
        setattr(agent, key, value)
    return agent


def test_task_shape_requires_verb_and_object():
    assert task_contract.has_task_shape("帮我改一下登录页")
    assert task_contract.has_task_shape("实现导出功能")
    assert task_contract.has_task_shape("搭个本地服务")
    assert not task_contract.has_task_shape("今天天气怎么样")
    assert not task_contract.has_task_shape("改天再说")


def test_extract_criteria_from_until_and_ensure_clauses():
    text = "把登录页改好，直到能正常登录为止；确保不报错。"
    criteria = task_contract.extract_criteria(text)
    assert "能正常登录为止" in criteria
    assert "不报错" in criteria


def test_criteria_skips_negated_yao_and_important():
    assert task_contract.extract_criteria("读三次，中间不要做别的事") == ""
    assert task_contract.extract_criteria("这是一件重要的事情") == ""
    assert task_contract.extract_criteria("做完要保存") == "保存"


def test_open_from_user_message_then_recall(caplog):
    caplog.set_level(logging.INFO, logger="agent.task_contract")
    agent = _agent()
    task_contract.maybe_open_from_user(agent, "帮我改一下登录页，直到能登录为止")
    contract = task_contract.current(agent)
    assert contract["goal"].startswith("帮我改一下登录页")
    assert contract["criteria"] == "能登录为止"
    assert "[task-contract] open" in caplog.text

    recall = task_contract.recall_text(agent)
    assert "任务合同" in recall and "能登录为止" in recall
    assert "还没交付" in recall


def test_open_from_more_than_five_tool_calls():
    agent = _agent(_turn_tool_calls=6, _turn_user_text="整理一下这周的发布记录")
    task_contract.maybe_open_from_tools(agent)
    assert task_contract.current(agent)["source"] == "tools"


def test_five_tool_calls_do_not_open():
    agent = _agent(_turn_tool_calls=5, _turn_user_text="整理一下这周的发布记录")
    task_contract.maybe_open_from_tools(agent)
    assert task_contract.current(agent) is None


def test_no_memory_store_does_not_open():
    agent = _agent(_memory_store=None)
    task_contract.maybe_open_from_user(agent, "帮我改一下登录页")
    assert task_contract.current(agent) is None


def test_summary_block_keeps_goal_and_criteria():
    agent = _agent()
    task_contract.maybe_open_from_user(agent, "实现导出功能，确保不丢字段")
    block = task_contract.summary_block(agent)
    assert "## 任务合同（压缩时必须保留）" in block
    assert "实现导出功能" in block
    assert "不丢字段" in block


def test_two_idle_turns_close_contract(caplog):
    caplog.set_level(logging.INFO, logger="agent.task_contract")
    agent = _agent()
    task_contract.maybe_open_from_user(agent, "帮我改一下登录页")

    agent._turn_had_related_call = False
    task_contract.note_turn_end(agent)
    assert task_contract.current(agent) is not None
    task_contract.note_turn_end(agent)
    assert task_contract.current(agent) is None
    assert "[task-contract] close reason=idle" in caplog.text


def test_related_tool_call_resets_idle_counter():
    agent = _agent()
    task_contract.maybe_open_from_user(agent, "帮我改一下登录页")
    agent._turn_had_related_call = False
    task_contract.note_turn_end(agent)
    agent._turn_had_related_call = True
    task_contract.note_turn_end(agent)
    assert task_contract.current(agent)["idle_turns"] == 0
