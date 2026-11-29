"""Zero 发行版的 ``hermes update`` 硬闸。

闸在加锁/预检/retarget 之前：带 ``.zero-fork`` 或没有 ``origin`` 时必须直接拒绝，
不能 stash、切换 checkout 或改动本地机器人数据。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli.zero_fork import MARKER, REFUSAL_MARKER, REFUSAL_NO_ORIGIN, zero_fork_refusal


def test_marker_refuses_even_with_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / MARKER).write_text("zero", encoding="utf-8")
    monkeypatch.setattr("hermes_cli.zero_fork._has_origin", lambda root: True)

    assert zero_fork_refusal(tmp_path) == REFUSAL_MARKER


def test_no_origin_refuses_without_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hermes_cli.zero_fork._has_origin", lambda root: False)

    assert zero_fork_refusal(tmp_path) == REFUSAL_NO_ORIGIN


def test_plain_install_with_origin_allows_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hermes_cli.zero_fork._has_origin", lambda root: True)

    assert zero_fork_refusal(tmp_path) is None


def test_default_config_disables_passive_update_checks() -> None:
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["updates"]["check"] is False
    assert DEFAULT_CONFIG["plugins"]["auto_update_check_hours"] == 0
    assert DEFAULT_CONFIG["plugins"]["auto_apply"] is False

