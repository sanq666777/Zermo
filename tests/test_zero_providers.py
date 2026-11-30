"""Zero 发行版的提供方列表过滤。

Nous Portal 是宿主订阅，Zero 不提供。它只从用户可见的列表里消失；
注册表、规范表、认证代码和已存配置仍保留，旧配置照常启动。
"""

from __future__ import annotations


def test_hidden_provider_matcher_is_case_and_space_insensitive() -> None:
    from hermes_cli.zero_providers import filter_hidden_providers, is_hidden_provider

    assert is_hidden_provider("nous")
    assert is_hidden_provider(" NOUS ")
    assert not is_hidden_provider("fireworks")

    rows = [
        {"slug": "nous", "name": "Nous Portal"},
        {"slug": "fireworks", "name": "Fireworks AI"},
        {"id": "nous"},
        {"provider_id": "nous"},
    ]
    assert [r.get("slug") or r.get("id") or r.get("provider_id") for r in filter_hidden_providers(rows)] == [
        "fireworks"
    ]


def test_provider_table_keeps_nous_but_lists_omit_it() -> None:
    from hermes_cli.auth import PROVIDER_REGISTRY
    from hermes_cli.models_catalog_static import CANONICAL_PROVIDERS, listed_canonical_providers

    # Compatibility: an old config that names `nous` still resolves.
    assert "nous" in PROVIDER_REGISTRY
    assert any(p.slug == "nous" for p in CANONICAL_PROVIDERS)

    # User-facing lists: no Nous row.
    assert all(p.slug != "nous" for p in listed_canonical_providers())


def test_oauth_catalog_has_no_nous_card() -> None:
    from hermes_cli.web_server_oauth import _OAUTH_PROVIDER_CATALOG

    assert all(entry["id"] != "nous" for entry in _OAUTH_PROVIDER_CATALOG)
    assert any(entry["id"] == "openai-codex" for entry in _OAUTH_PROVIDER_CATALOG)


def test_tool_provider_lists_hide_the_managed_nous_subscription_rows() -> None:
    from types import SimpleNamespace

    from hermes_cli.tools_config import TOOL_CATEGORIES
    from hermes_cli.tools_config_providers import _visible_providers

    features = SimpleNamespace(account_info=None, nous_auth_present=False)
    for key in ("web", "tts", "image_gen", "video_gen", "browser"):
        rows = _visible_providers(TOOL_CATEGORIES[key], {}, features=features)
        assert all("Nous" not in str(row.get("name", "")) for row in rows), key
        assert all(not row.get("managed_nous_feature") for row in rows), key


def test_model_picker_rows_drop_nous_but_keep_the_current_model_on_other_rows() -> None:
    from hermes_cli.model_switch_providers import _finalize_picker_rows

    rows = [
        {"slug": "nous", "provider_id": "nous", "is_current": True, "models": ["nous/welcome"], "total_models": 1},
        {"slug": "anthropic", "provider_id": "anthropic", "is_current": False, "models": ["claude"], "total_models": 1},
    ]

    out = _finalize_picker_rows(rows, {}, "claude")

    assert [r["slug"] for r in out] == ["anthropic"]
    assert out[0]["models"] == ["claude"]
