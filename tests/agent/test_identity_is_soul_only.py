"""Identity lives only in SOUL.md: the built system prompt carries no name block,
no model mention, no "你是谁" script.

The owner's rules: never write the identity, never name the model (it is a
relay switch, and the agent detects it itself); the official structure is kept
and only the name changes (Hermes -> Zero). Any template sentence we invented
("我是 Zero，住在 Hermes 里") is out too.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import pytest
except ImportError:  # pragma: no cover — local smoke runs without pytest installed
    pytest = SimpleNamespace(mark=SimpleNamespace(parametrize=lambda *a, **k: (lambda fn: fn)))


APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from agent.system_prompt import build_system_prompt_parts  # noqa: E402


def _make_agent(**overrides):
    base = dict(
        load_soul_identity=True,
        skip_context_files=True,
        valid_tool_names=[],
        _task_completion_guidance=False,
        _tool_use_enforcement=False,
        _environment_probe=False,
        _kanban_worker_guidance="",
        _memory_store=None,
        _memory_manager=None,
        model="kimi-k2.6",
        provider="",
        platform="",
        pass_session_id=False,
        session_id="",
        _emit_status=lambda *_a, **_k: None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _zero_home(tmp_path: Path) -> Path:
    home = tmp_path / "profiles" / "zero"
    home.mkdir(parents=True)
    (home / "SOUL.md").write_text(
        "# Soul.md\n\nYou are not a chatbot. You are becoming a real, flesh-and-blood person.\n",
        encoding="utf-8")
    return home


def test_built_prompt_has_no_name_block_no_model(tmp_path):
    """The stable tier is SOUL.md + the code-owned blocks; nothing about identity or
    the borrowed model may appear in code we added."""
    home = _zero_home(tmp_path)
    agent = _make_agent()
    with (
        patch("agent.system_prompt._agent_home", lambda a: home),
        patch("agent.prompt_builder.build_environment_hints", return_value=""),
    ):
        parts = build_system_prompt_parts(agent)
    stable = parts["stable"]
    assert "You are not a chatbot." in stable, "SOUL.md must reach the stable tier"

    for forbidden in (
        "## 名字",
        "你是谁",
        "你的名字是",
        "kimi-k2",          # the model the agent is currently borrowing
        "你借用的模型",
        "住在 Hermes 里",
    ):
        assert forbidden not in stable, f"stable tier must not contain {forbidden!r}"


def test_model_name_absent_even_without_soul(tmp_path):
    """A home with no SOUL.md falls back to the official default identity; the
    system prompt still must not name any model."""
    home = tmp_path / "profiles" / "default"
    home.mkdir(parents=True)
    agent = _make_agent(load_soul_identity=False)
    with (
        patch("agent.system_prompt._agent_home", lambda a: home),
        patch("agent.prompt_builder.build_environment_hints", return_value=""),
        patch("agent.prompt_builder.load_soul_md", return_value=""),
    ):
        parts = build_system_prompt_parts(agent)
    stable = parts["stable"]
    assert "kimi-k2" not in stable
    assert "## 名字" not in stable and "你是谁" not in stable


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
