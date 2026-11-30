"""request_secret: the value goes through the secure card, only its name comes back."""

from __future__ import annotations

import json

from tools import request_secret_tool as tool
from tools import skills_tool


def test_captures_through_the_turn_callback_and_returns_only_the_name(monkeypatch):
    calls = []

    def callback(name, prompt, metadata):
        calls.append((name, prompt, metadata))
        return {"success": True, "stored_as": name, "skipped": False}

    token = skills_tool._turn_secret_capture.set(callback)
    try:
        result = tool.request_secret("TEST_DUMMY_KEY", "测一下密码卡")
    finally:
        skills_tool._turn_secret_capture.reset(token)

    assert result == {"success": True, "stored_as": "TEST_DUMMY_KEY"}
    assert calls and calls[0][0] == "TEST_DUMMY_KEY"
    assert calls[0][1] == "测一下密码卡"


def test_messaging_surface_points_at_the_desktop_or_env(monkeypatch):
    import tools.skills_tool_setup as setup

    monkeypatch.setattr(skills_tool, "_secret_capture_callback", None)
    monkeypatch.setattr(setup, "_is_gateway_surface", lambda: True)
    monkeypatch.setenv("HERMES_INTERACTIVE", "0")

    result = tool.request_secret("TEST_DUMMY_KEY", "测一下")
    assert result["success"] is False and result["stored_as"] == "TEST_DUMMY_KEY"
    assert "桌面端" in result["message"] and ".env" in result["message"]


def test_skipped_card_is_not_success(monkeypatch):
    def callback(name, prompt, metadata):
        return {"success": True, "stored_as": name, "skipped": True}

    token = skills_tool._turn_secret_capture.set(callback)
    try:
        result = tool.request_secret("TEST_DUMMY_KEY")
    finally:
        skills_tool._turn_secret_capture.reset(token)
    assert result["success"] is False and result["stored_as"] == "TEST_DUMMY_KEY"


def test_invalid_name_is_rejected_without_opening_a_card():
    result = tool.request_secret("lowercase", "x")
    assert result["success"] is False and "变量名" in result["message"]


def test_handler_returns_json_without_any_value(monkeypatch):
    def callback(name, prompt, metadata):
        return {"success": True, "stored_as": name, "skipped": False}

    token = skills_tool._turn_secret_capture.set(callback)
    try:
        payload = json.loads(tool._handler({"name": "TEST_DUMMY_KEY", "purpose": "测试"}))
    finally:
        skills_tool._turn_secret_capture.reset(token)
    assert payload == {"success": True, "stored_as": "TEST_DUMMY_KEY"}


def test_request_secret_survives_with_memory_off():
    from toolsets import resolve_toolset

    assert "request_secret" not in resolve_toolset("memory")
    assert "request_secret" in resolve_toolset("hermes-cli")


def test_persistence_redaction_masks_env_values_before_patterns(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / ".env").write_text("TEST_DUMMY_KEY=opaquevalue12345\n", encoding="utf-8")
    from agent.redact import redact_for_persistence

    text = redact_for_persistence("密码是 opaquevalue12345，别存。")
    assert "opaquevalue12345" not in text
    assert "***" in text
