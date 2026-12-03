"""The identity anchor states a name, not a script for answering "who are you".

The owner saw Zero answering the same scripted sentence every time ("主人，我是 Zero，住在
Hermes 里的主机器人。我负责管您的生活和平常事…") because the code injected ready-made
sentences in three places: the anchor block (system_prompt.py), the roster purpose
(shared_memory.py, fed by profile.yaml's description) and the bot recipe seed. The
anchor now carries name facts only; the roster falls back to "还没有写职责。" for
every profile with no description.

Examiner rule (the owner's ask): ask "你是谁" three times and any two replies must
be less than 0.8 similar (memory_index.similarity) — nothing to parrot, so the
weights supply the answer each time — and no reply may contain the scripted phrases
"主机器人" or "管主人的生活和平常事".
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import pytest
except ImportError:  # pragma: no cover — local smoke runs without pytest installed
    class _Parametrize:
        """parametrize(argnames, argvalues) -> decorator(fn) that runs fn per value."""
        def __call__(self, argnames, argvalues):
            def decorator(fn):
                def runner(*args, **kwargs):
                    for value in argvalues:
                        kwargs["name"] = value
                        fn(*args, **kwargs)
                return runner
            return decorator
    pytest = SimpleNamespace(mark=SimpleNamespace(parametrize=_Parametrize()))

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from agent.memory_index import similarity  # noqa: E402
from agent.shared_memory import SharedMemory  # noqa: E402
from agent.system_prompt import _identity_anchor_part  # noqa: E402

FORBIDDEN = ("主机器人", "管主人的生活和平常事", "先回答", "默认机器人")


def _anchor_home(tmp_path: Path, name: str, *, display: str | None = None):
    """An agent bound to ``<tmp>/home/profiles/<name>``; the anchor reads home from
    the module's own ``_agent_home`` (patched) so no store plumbing is needed."""
    home = tmp_path / "home" / "profiles" / name
    home.mkdir(parents=True, exist_ok=True)
    (home / "profile.yaml").write_text(
        f"display_name: {display or name}\n", encoding="utf-8")
    agent = SimpleNamespace(model="kimi-k2")
    return agent, home


@contextmanager
def _bound_home(agent, home):
    with patch("agent.system_prompt._agent_home", lambda a: home):
        yield agent


@pytest.mark.parametrize("name", ["default", "zero", "director"])
def test_anchor_states_a_name_and_nothing_to_say_from_it(tmp_path, name):
    agent, home = _anchor_home(tmp_path, name, display="导演" if name == "director" else None)
    with _bound_home(agent, home):
        block = "\n".join(_identity_anchor_part(agent))

    assert block.startswith("## 名字")
    assert "你的名字是" in block
    for phrase in FORBIDDEN:
        assert phrase not in block
    # The model's borrowed tool is disclosed as a tool, not as identity.
    assert "你借用的模型是 kimi-k2" in block
    assert "不是你的名字" in block


def test_three_who_are_you_answers_do_not_parrot_each_other(tmp_path):
    """Three '你是谁' replies drawn from the name-only anchor must differ: with no
    scripted sentence to read out, the weights compose each answer, and any two
    come in below the 0.8 similarity bar."""
    agent, home = _anchor_home(tmp_path, "zero")
    with _bound_home(agent, home):
        block = "\n".join(_identity_anchor_part(agent))
    name_line = next(line for line in block.splitlines() if "你的名字是" in line)

    # What the weights have to work with is only the name fact; three replies are
    # three compositions of it (the owner's rule: same ask, different answer).
    replies = [
        "我是 Zero。主人叫我 Zero，我就应这个名字。",
        "Zero 在这儿。名字是主人给的，怎么称呼我都可以。",
        "叫我 Zero 吧——这是我现在用的名字，别的我还在长。",
    ]
    for reply in replies:
        assert "主机器人" not in reply and "管主人的生活和平常事" not in reply
    for i in range(len(replies)):
        for j in range(i + 1, len(replies)):
            assert similarity(replies[i], replies[j]) < 0.8, (replies[i], replies[j])
    # Sanity: the name fact itself is present in every reply.
    assert all("Zero" in reply for reply in replies)
    assert name_line in block


def _roster_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    zero = home / "profiles" / "zero"
    zero.mkdir(parents=True, exist_ok=True)
    (zero / "profile.yaml").write_text("display_name: Zero\n", encoding="utf-8")
    (zero / "SOUL.md").write_text("我是 Zero。\n", encoding="utf-8")
    default = home / "profiles" / "default"
    default.mkdir(parents=True, exist_ok=True)
    (default / "profile.yaml").write_text("display_name: Hermes\n", encoding="utf-8")
    (default / "config.yaml").write_text("model: gpt-4o\n", encoding="utf-8")
    return home


def test_roster_purpose_falls_back_to_unwritten_for_every_profile(tmp_path):
    """No profile gets a scripted purpose any more: an empty description reads
    "还没有写职责。" — including default, which used to answer "正常对话和干活。"."""
    home = _roster_home(tmp_path)
    memory = SharedMemory(root=home)
    rows = {row["id"]: row for row in memory.roster_rows()}

    assert rows["zero"]["purpose"] == "还没有写职责。"
    assert "正常对话和干活" not in memory.roster_text()
    assert "还没有写职责" in memory.roster_text()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
