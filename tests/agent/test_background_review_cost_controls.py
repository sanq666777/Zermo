"""Unit coverage for the background-review aux-model selector + routed digest.

Covers the two behaviors this change adds:
  • _resolve_review_runtime — auto/same-model → not routed (main model, warm
    cache); a configured different model → routed with resolved credentials.
  • _digest_history — compact replay used ONLY on the routed path (recent tail
    verbatim + a digest of older turns), preserving role alternation.

Pure-function / config-driven; no live model calls.
"""
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from agent import background_review as br


def _msg(role, content, tool_calls=None):
    m = {"role": role, "content": content}
    if tool_calls:
        m["tool_calls"] = tool_calls
    return m


# ---------------------------------------------------------------------------
# _resolve_review_runtime — the aux-model selector
# ---------------------------------------------------------------------------

class _FakeAgent:
    def __init__(self, provider="openai-codex", model="gpt-5.5"):
        self.provider = provider
        self.model = model
        self._credential_pool: Any = None
        self.request_overrides = {}
        self.max_tokens: int | None = None

    def _current_main_runtime(self):
        return {
            "api_key": "parent-key",
            "base_url": "https://chatgpt.com/backend-api/codex",
            "api_mode": "codex_app_server",
        }


def test_routing_auto_inherits_parent_and_downgrades_codex_app_server():
    agent = _FakeAgent()
    cfg = {"auxiliary": {"background_review": {"provider": "auto", "model": ""}}}
    with patch("hermes_cli.config.load_config", return_value=cfg), patch("hermes_cli.config.load_config_readonly", return_value=cfg):
        rt = br._resolve_review_runtime(agent)
    assert rt["routed"] is False
    assert rt["provider"] == "openai-codex"
    assert rt["model"] == "gpt-5.5"
    assert rt["api_mode"] == "codex_responses"  # downgraded so agent-loop tools dispatch


def test_routing_to_different_model_marks_routed_and_resolves_credentials():
    agent = _FakeAgent()
    cfg = {"auxiliary": {"background_review": {
        "provider": "openrouter", "model": "google/gemini-3-flash-preview",
    }}}
    fake_rp = {
        "provider": "openrouter", "api_key": "or-key",
        "base_url": "https://openrouter.ai/api/v1", "api_mode": "chat_completions",
        "credential_pool": "routed-pool",
        "request_overrides": {"extra_body": {"store": False}},
        "max_output_tokens": 2048,
    }
    with patch("hermes_cli.config.load_config", return_value=cfg), patch("hermes_cli.config.load_config_readonly", return_value=cfg), \
         patch("hermes_cli.runtime_provider.resolve_runtime_provider", return_value=fake_rp):
        rt = br._resolve_review_runtime(agent)
    assert rt["routed"] is True
    assert rt["provider"] == "openrouter"
    assert rt["model"] == "google/gemini-3-flash-preview"
    assert rt["api_key"] == "or-key"
    assert rt["credential_pool"] == "routed-pool"
    assert rt["request_overrides"] == {"extra_body": {"store": False}}
    assert rt.get("max_tokens") is None


def test_unrouted_runtime_keeps_parent_pool_and_overrides():
    agent = _FakeAgent()
    agent._credential_pool = "parent-pool"
    agent.request_overrides = {"service_tier": "priority"}
    agent.max_tokens = 4096
    with patch("hermes_cli.config.load_config", return_value={}), patch("hermes_cli.config.load_config_readonly", return_value={}):
        rt = br._resolve_review_runtime(agent)
    assert rt["credential_pool"] == "parent-pool"
    assert rt["request_overrides"] == {"service_tier": "priority"}
    assert rt["max_tokens"] == 4096


def test_routing_same_model_as_parent_is_not_routed():
    agent = _FakeAgent(provider="openrouter", model="anthropic/claude-opus-4.8")
    cfg = {"auxiliary": {"background_review": {
        "provider": "openrouter", "model": "anthropic/claude-opus-4.8",
    }}}
    with patch("hermes_cli.config.load_config", return_value=cfg), patch("hermes_cli.config.load_config_readonly", return_value=cfg):
        rt = br._resolve_review_runtime(agent)
    assert rt["routed"] is False  # same model/provider → keep full-replay path


def test_routing_resolution_failure_falls_back_to_parent():
    agent = _FakeAgent()
    cfg = {"auxiliary": {"background_review": {
        "provider": "openrouter", "model": "google/gemini-3-flash-preview",
    }}}
    with patch("hermes_cli.config.load_config", return_value=cfg), patch("hermes_cli.config.load_config_readonly", return_value=cfg), \
         patch("hermes_cli.runtime_provider.resolve_runtime_provider",
               side_effect=RuntimeError("boom")):
        rt = br._resolve_review_runtime(agent)
    assert rt["routed"] is False
    assert rt["provider"] == "openai-codex"


# ---------------------------------------------------------------------------
# _digest_history — routed-path compact replay
# ---------------------------------------------------------------------------

def test_digest_under_tail_returns_full():
    msgs = [_msg("user", "hi"), _msg("assistant", "hello")]
    assert br._digest_history(msgs, tail=24) == msgs


def test_digest_collapses_old_keeps_tail_verbatim():
    msgs = []
    for i in range(60):
        msgs.append(_msg("user", f"u{i} " + "x" * 50))
        msgs.append(_msg("assistant", f"a{i} " + "y" * 50))
    out = br._digest_history(msgs, tail=10)
    # First message is the synthetic digest (user role → alternation preserved).
    assert out[0]["role"] == "user"
    # Recent tail preserved verbatim.
    assert out[-1] == msgs[-1]
    assert len(out) == 11  # 1 digest + 10 tail


def test_short_snapshot_replays_whole_for_cache_warmth():
    msgs = []
    for i in range(6):
        msgs.append(_msg("user", f"u{i} " + "x" * 500))
        msgs.append(_msg("assistant", f"a{i} " + "y" * 500))
    agent = SimpleNamespace(_last_review_upto=0)
    assert br._review_history(agent, msgs, routed=False) == msgs


def _tool_heavy(rounds: int = 50) -> list[dict]:
    """Heavy tool output early, small recent rounds: the digest can vacate the old bulk
    while keeping the verbatim tail small."""
    msgs = []
    for i in range(rounds):
        big = 20000 if i < 30 else 100
        msgs.append(_msg("user", f"U{i}"))
        msgs.append(_msg("assistant", "", tool_calls=[
            {"function": {"name": "terminal", "arguments": "{}"}}]))
        msgs.append({"role": "tool", "content": f"T{i} " + "z" * big})
    return msgs


def test_digest_wins_when_tool_outputs_make_it_much_cheaper():
    msgs = _tool_heavy()
    agent = SimpleNamespace(_last_review_upto=90)

    out = br._review_history(agent, msgs, routed=False)

    assert len(out) < len(msgs)
    assert out[0]["role"] == "user"
    digest = out[0]["content"]
    assert "T10 " not in digest  # reviewed already
    assert "T40 " in digest  # written after the last review


def test_user_heavy_snapshot_replays_whole_because_the_cache_is_cheaper():
    msgs = []
    for i in range(40):
        msgs.append(_msg("user", f"OLD{i} " + "x" * 1200))
        msgs.append(_msg("assistant", f"ans{i} " + "y" * 200))
    agent = SimpleNamespace(_last_review_upto=0)

    # summarising user prose barely compresses it, so 0.1×replay beats a full-price digest
    assert br._review_history(agent, msgs, routed=False) == msgs


def test_snapshot_past_sixty_percent_of_budget_always_digests():
    msgs = []
    for i in range(15):
        msgs.append(_msg("user", f"u{i} " + "x" * 200))
        msgs.append(_msg("assistant", f"a{i} " + "y" * 200))
    agent = SimpleNamespace(_last_review_upto=0)

    out = br._review_history(agent, msgs, routed=False, budget_tokens=100)

    assert len(out) < len(msgs) and out[0]["role"] == "user"


def test_digest_keeps_long_tool_results_by_head_and_tail():
    msgs = []
    for i in range(40):
        msgs.append(_msg("user", f"u{i}"))
        msgs.append(_msg("assistant", "", tool_calls=[
            {"function": {"name": "terminal", "arguments": "{}"}}]))
        msgs.append({"role": "tool", "content": "HEAD" + "w" * 3000 + "TAIL_ERROR"})
    out = br._digest_history(msgs, tail=2)
    digest = out[0]["content"]
    assert "HEAD" in digest and "TAIL_ERROR" in digest
    assert "w" * 1000 not in digest


def test_digest_does_not_open_tail_on_a_tool_message():
    msgs = []
    for i in range(40):
        msgs.append(_msg("user", "u" + "x" * 50))
        msgs.append(_msg("assistant", "", tool_calls=[
            {"function": {"name": "terminal", "arguments": "{}"}}]))
        msgs.append({"role": "tool", "content": "result " + "w" * 50})
    out = br._digest_history(msgs, tail=2)
    # The verbatim tail (after the digest) must not begin on a bare tool message.
    assert out[1]["role"] != "tool"




# ---------------------------------------------------------------------------
# Cost / configurability controls (issue #87250)
# ---------------------------------------------------------------------------



def test_enabled_false_disables_automatic_review():
    cfg = {"auxiliary": {"background_review": {"enabled": False}}}
    with patch("hermes_cli.config.load_config_readonly", return_value=cfg):
        assert br.load_background_review_settings()[0] is False


def test_unresolvable_review_provider_falls_back_with_visible_warning(caplog):
    """The fork silently ran on the main model with only a debug line (#116055): the fallback must
    name the configured provider and reason at WARNING and reach the agent's user-visible warning rail."""
    import logging

    agent = _FakeAgent()
    emitted = []
    agent._emit_warning = emitted.append
    cfg = {"auxiliary": {"background_review": {"provider": "no-such-provider", "model": "review-model"}}}
    with patch("hermes_cli.config.load_config", return_value=cfg), patch("hermes_cli.config.load_config_readonly", return_value=cfg):
        with caplog.at_level(logging.WARNING, logger="agent.background_review"):
            rt = br._resolve_review_runtime(agent)
            br._resolve_review_runtime(agent)

    assert rt["routed"] is False and rt["model"] == "gpt-5.5"
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings and all("no-such-provider" in w and "review-model" in w for w in warnings)
    assert len(emitted) == 1 and "no-such-provider" in emitted[0]  # once per agent on the user rail
