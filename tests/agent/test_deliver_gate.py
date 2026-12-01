"""交付闸门：改动之后有没有验证，RED 推一次，推完代码追加「未验证」。"""

import json
import logging
from types import SimpleNamespace

from agent import deliver_gate


def _agent():
    return SimpleNamespace(
        _turn_file_mutation_paths=set(),
        _turn_seq=0,
        _turn_tool_calls=0,
        _turn_last_mutation_seq=-1,
        _turn_verify_seq=-1,
        _turn_verify_cmd="",
        _turn_had_related_call=False,
        _deliver_gate_nudges=0,
        _deliver_gate_note_emitted=False,
        _turn_user_text="",
        _memory_store=object(),
    )


def _write(agent, path="D:/repo/app.py"):
    agent._turn_file_mutation_paths.add(path)
    deliver_gate.note_tool_outcome(
        agent, "write_file", {"path": path},
        json.dumps({"success": True, "bytes_written": 12}), is_error=False)


def _terminal(agent, command, exit_code=0):
    deliver_gate.note_tool_outcome(
        agent, "terminal", {"command": command},
        json.dumps({"output": "ok", "exit_code": exit_code}), is_error=exit_code != 0)


def test_verification_command_classification():
    assert deliver_gate.is_verification_command("python -m pytest -q")
    assert deliver_gate.is_verification_command("npm run build")
    assert deliver_gate.is_verification_command("python scripts/check.py")
    assert deliver_gate.is_verification_command("python -c 'print(1)'")
    assert deliver_gate.is_verification_command("hermes verify --json")
    assert deliver_gate.is_verification_command("node tool.js --dry-run")
    assert not deliver_gate.is_verification_command("git status")
    assert not deliver_gate.is_verification_command("cat app.py")
    assert not deliver_gate.is_verification_command("")


def test_edit_without_verification_is_red_then_green_after_test():
    agent = _agent()
    _write(agent)
    assert deliver_gate.evaluate(agent)["status"] == "red"

    _terminal(agent, "python -m pytest -q")
    verdict = deliver_gate.evaluate(agent)
    assert verdict["status"] == "green"
    assert verdict["verified_by"] == "python -m pytest -q"


def test_verification_before_the_edit_does_not_count():
    agent = _agent()
    _terminal(agent, "pytest")
    _write(agent)
    assert deliver_gate.evaluate(agent)["status"] == "red"


def test_failed_verification_does_not_count():
    agent = _agent()
    _write(agent)
    _terminal(agent, "pytest", exit_code=1)
    assert deliver_gate.evaluate(agent)["status"] == "red"


def test_no_tool_edit_skips_even_when_paths_are_injected():
    agent = _agent()
    agent._turn_file_mutation_paths = {"changed.py"}
    assert deliver_gate.evaluate(agent)["status"] == "skip"


def test_stop_gate_nudges_once_then_appends_unverified_line(caplog):
    caplog.set_level(logging.INFO, logger="agent.deliver_gate")
    agent = _agent()
    _write(agent)

    nudge, note = deliver_gate.evaluate_stop(agent)
    assert nudge and "没有跑任何验证" in nudge
    assert note is None
    assert "[deliver-gate] RED" in caplog.text and "nudge=1" in caplog.text

    agent._deliver_gate_nudges = 1
    nudge, note = deliver_gate.evaluate_stop(agent)
    assert nudge is None
    assert note and note.startswith("未验证：")
    assert "app.py" in note
    assert "final=1" in caplog.text


def test_green_logs_verified_by_and_closes_contract(caplog):
    caplog.set_level(logging.INFO)
    agent = _agent()
    agent._task_contract = {"goal": "改登录页", "criteria": "", "source": "user", "idle_turns": 0}
    _write(agent)
    _terminal(agent, "pytest")
    nudge, note = deliver_gate.evaluate_stop(agent)
    assert (nudge, note) == (None, None)
    assert "[deliver-gate] GREEN" in caplog.text
    assert agent._task_contract is None
    assert "[task-contract] close reason=delivered" in caplog.text


def test_unverified_line_names_files():
    line = deliver_gate.unverified_line(["D:/repo/a.py", "D:/repo/b.py"])
    assert line == "未验证：本轮改了 a.py、b.py，没有跑验证。"
