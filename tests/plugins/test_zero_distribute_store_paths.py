"""zero-distribute 的数据目录由插件显式传入，不按插件位置或当前工作目录回推。

回归：源码树里出现过 ``app/distribution``（jobs/profiles/storage/tmp/service.log）——
store.js 从 ``__dirname`` 往上四级推 HOME，插件被拷到别处运行就会把账号、cookie 和
发布任务写进源码树。现在 store.js 只认 ``HERMES_DIST_DATA``，缺了直接报错；
插件发现端口上的服务属于另一个 home 时也不复用。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2]
STORE = APP / "plugins" / "zero-distribute" / "service" / "lib" / "store.js"
PLUGIN = APP / "plugins" / "zero-distribute" / "__init__.py"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="需要 node 才能验证 service 的路径解析")


def _read_store(cwd: Path, *, home: str | None, dist: str | None) -> subprocess.CompletedProcess:
    """在 *cwd* 里 require store.js，返回打印 HOME/DIST 的进程结果。"""
    env = {key: value for key, value in os.environ.items()
           if key not in ("HERMES_HOME", "HERMES_DIST_DATA")}
    if home is not None:
        env["HERMES_HOME"] = home
    if dist is not None:
        env["HERMES_DIST_DATA"] = dist
    cwd.mkdir(parents=True, exist_ok=True)
    script = (
        "const store = require(" + json.dumps(str(STORE)) + ");"
        "process.stdout.write(JSON.stringify({home: store.HOME, dist: store.DIST}));"
    )
    return subprocess.run([NODE, "-e", script], cwd=str(cwd), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=30)


@needs_node
def test_dist_comes_from_the_explicit_data_dir_not_the_working_directory(tmp_path):
    home = tmp_path / "home"
    dist = home / "distribution"
    elsewhere = tmp_path / "elsewhere"
    completed = _read_store(elsewhere, home=str(home), dist=str(dist))
    assert completed.returncode == 0, completed.stderr
    parsed = json.loads(completed.stdout)
    assert Path(parsed["home"]).resolve() == home.resolve()
    assert Path(parsed["dist"]).resolve() == dist.resolve()
    assert not (elsewhere / "distribution").exists()


@needs_node
def test_missing_data_dir_is_an_error_not_a_fallback(tmp_path):
    # Even with HERMES_HOME set, the service refuses to guess the data dir.
    completed = _read_store(tmp_path / "elsewhere", home=str(tmp_path / "home"), dist=None)
    assert completed.returncode != 0
    assert "HERMES_DIST_DATA" in completed.stderr


@needs_node
def test_home_falls_back_to_the_data_dir_parent(tmp_path):
    dist = tmp_path / "home" / "distribution"
    completed = _read_store(tmp_path / "elsewhere", home=None, dist=str(dist))
    assert completed.returncode == 0, completed.stderr
    parsed = json.loads(completed.stdout)
    assert Path(parsed["home"]).resolve() == dist.parent.resolve()


def _load_plugin():
    spec = importlib.util.spec_from_file_location("zero_distribute_plugin", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_service_from_another_home_is_refused(tmp_path, monkeypatch):
    module = _load_plugin()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    other = tmp_path / "other" / "distribution"
    monkeypatch.setattr(module, "_health", lambda **_kw: {"ok": True, "data": str(other)})
    assert module._ensure_service() is None
    assert "另一个 home" in module._last_error
    result = module._request("/jobs")
    assert result["ok"] is False and "另一个 home" in result["error"]


def test_service_from_the_same_home_is_reused(tmp_path, monkeypatch):
    module = _load_plugin()
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    info = {"ok": True, "data": str(home / "distribution"), "version": "test"}
    monkeypatch.setattr(module, "_health", lambda **_kw: dict(info))
    assert module._ensure_service() == info


def test_stop_service_terminates_only_the_child_it_started(monkeypatch):
    module = _load_plugin()

    class FakeProc:
        def __init__(self):
            self.terminated = False
            self.killed = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.killed = True

    proc = FakeProc()
    monkeypatch.setattr(module, "_process", proc)
    module._stop_service()
    assert proc.terminated and not proc.killed

    # A reused service belongs to another process; we must not stop it.
    monkeypatch.setattr(module, "_process", None)
    module._stop_service()


def test_attempt_env_gets_its_own_dist_port(tmp_path):
    from agent.examiner import ExamCase, _attempt_env

    case = ExamCase(id="port", kind="should", turns=["hi"],
                    checks=[{"tool_called": "read_file"}])
    env = _attempt_env(tmp_path / "home", case)
    assert int(env["HERMES_DIST_PORT"]) >= 3782
