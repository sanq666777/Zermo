"""发布中心冷启动：默认档案后台预热分发服务，命名档案不抢端口。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "zero-distribute" / "__init__.py"


def _load_plugin():
    spec = importlib.util.spec_from_file_location("zero_distribute_autostart", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_autostart_runs_once_and_logs_ok(tmp_path, monkeypatch):
    module = _load_plugin()
    monkeypatch.setattr(module, "_is_default_profile", lambda: True)
    monkeypatch.setattr(module, "_health", lambda *a, **k: None)
    monkeypatch.setattr(module, "_expected_dist", lambda: tmp_path / "distribution")
    calls = []
    monkeypatch.setattr(module, "_ensure_service", lambda timeout=25.0: calls.append(timeout) or {"ok": True})
    monkeypatch.setattr(module, "_autostart_started", False)

    module._autostart_service()
    module._autostart_service()

    assert calls == [10.0]


def test_autostart_skips_named_profile(tmp_path, monkeypatch):
    module = _load_plugin()
    monkeypatch.setattr(module, "_is_default_profile", lambda: False)
    monkeypatch.setattr(module, "_ensure_service", lambda **kw: (_ for _ in ()).throw(AssertionError("called")))
    monkeypatch.setattr(module, "_autostart_started", False)

    module._autostart_service()
