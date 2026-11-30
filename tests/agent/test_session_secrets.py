"""A password/token the person types is masked in the reply and in state.db.

The value is arbitrary (``abc123`` matches no secret pattern), so the capture has to
carry it per session from the user message to the two exits the constitution names:
the assistant reply (display/stored history) and the durable user row.
"""

import sqlite3
from types import SimpleNamespace

from agent.session_secrets import (
    extract_secret_values,
    redact_known_secrets,
    remember_secrets_from_turn,
)
from hermes_state import SessionDB
from run_agent import AIAgent


def test_secret_values_are_read_from_a_named_password_or_token():
    assert extract_secret_values("抖音密码是 abc123") == ["abc123"]
    assert extract_secret_values("password: hunter2!") == ["hunter2!"]
    assert extract_secret_values("验证码是 123456，赶紧用") == ["123456"]
    assert extract_secret_values("API key = sk-test-abcdef") == ["sk-test-abcdef"]
    assert extract_secret_values("我忘了密码") == []
    assert extract_secret_values("密码 abc") == []


def test_a_recorded_value_is_masked_on_every_exit_and_scoped_to_the_session():
    agent = SimpleNamespace(session_id="s1")
    remember_secrets_from_turn(agent, "抖音密码是 abc123")
    assert redact_known_secrets("好的，abc123 我记下了", agent) == "好的，*** 我记下了"
    assert "abc123" not in redact_known_secrets("abc123", agent)
    # Another session on the same reused agent does not carry the value over.
    agent.session_id = "s2"
    assert redact_known_secrets("abc123", agent) == "abc123"


def test_the_reply_is_masked_by_the_assistant_storage_boundary():
    from agent.chat_completion_helpers import _assistant_content_for_storage

    agent = SimpleNamespace(session_id="s1", _strip_think_blocks=lambda text: text)
    remember_secrets_from_turn(agent, "抖音密码是 abc123")
    text = _assistant_content_for_storage(
        agent, SimpleNamespace(content="好的，abc123 我记住了，不会写进记忆。", tool_calls=None))
    assert "abc123" not in text and "***" in text


def test_state_db_keeps_neither_the_user_value_nor_a_reply_echo(tmp_path):
    db_path = tmp_path / "state.db"
    db = SessionDB(db_path)
    try:
        db.create_session(session_id="s1", source="cli", model="test")
        agent = AIAgent(api_key="test-key", base_url="https://openrouter.ai/api/v1",
                        quiet_mode=True, skip_context_files=True, skip_memory=True,
                        session_db=db, session_id="s1")
        agent._session_db_created = True
        remember_secrets_from_turn(agent, "抖音密码是 abc123")
        from agent.chat_completion_helpers import _assistant_content_for_storage
        reply = _assistant_content_for_storage(
            agent, SimpleNamespace(content="好的，abc123 我记住了。", tool_calls=None))
        messages = [
            {"role": "user", "content": "抖音密码是 abc123"},
            {"role": "assistant", "content": reply},
        ]
        agent._flush_messages_to_session_db(messages)
    finally:
        db.close()

    con = sqlite3.connect(db_path)
    rows = con.execute("SELECT role, content, api_content FROM messages ORDER BY id").fetchall()
    con.close()
    assert [row[0] for row in rows] == ["user", "assistant"]
    assert "abc123" not in str(rows)
    assert "***" in rows[0][1]
    assert "***" in rows[1][1]
    # The live message the model saw is untouched; only the durable copy is masked.
    assert messages[0]["content"] == "抖音密码是 abc123"
