"""分发服务找 node：先用手边随包的，再退回 PATH。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "zero-distribute" / "__init__.py"


def _load_plugin():
    spec = importlib.util.spec_from_file_location("zero_distribute_node", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def test_bundled_node_is_found_from_the_running_python(tmp_path, monkeypatch):
    payload = tmp_path / "agent-payload"
    python_exe = _touch(payload / "venv" / "Scripts" / "python.exe")
    node = _touch(payload / "tools" / "node-26.12.1-win32-x64" / "node.exe")
    module = _load_plugin()

    monkeypatch.setattr(module.sys, "executable", str(python_exe))
    monkeypatch.setattr(module, "get_hermes_home", lambda: tmp_path / "home")
    monkeypatch.setattr(module.shutil, "which", lambda name: None)

    assert module._node_exe() == str(node)


def test_missing_path_and_bundle_returns_none(tmp_path, monkeypatch):
    python_exe = _touch(tmp_path / "venv" / "Scripts" / "python.exe")
    module = _load_plugin()

    monkeypatch.setattr(module.sys, "executable", str(python_exe))
    monkeypatch.setattr(module, "get_hermes_home", lambda: tmp_path / "home")
    monkeypatch.setattr(module.shutil, "which", lambda name: None)

    assert module._node_exe() is None
