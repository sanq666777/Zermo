"""zero-distribute 的数据目录只认 HERMES_HOME，不按插件位置或当前工作目录拼。

回归：源码树里出现过 ``app/distribution``（jobs/profiles/storage/tmp/service.log）——
store.js 从 ``__dirname`` 往上四级推 HOME，插件被拷到别处运行就会把账号、cookie 和
发布任务写进源码树。现在缺 HERMES_HOME 直接报错，不回退到 cwd。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2]
STORE = APP / "plugins" / "zero-distribute" / "service" / "lib" / "store.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="需要 node 才能验证 service 的路径解析")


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


def test_dist_lives_under_hermes_home_not_the_working_directory(tmp_path):
    home = tmp_path / "home"
    elsewhere = tmp_path / "elsewhere"
    completed = _read_store(elsewhere, home=str(home), dist=None)
    assert completed.returncode == 0, completed.stderr
    parsed = json.loads(completed.stdout)
    assert Path(parsed["home"]).resolve() == home.resolve()
    assert Path(parsed["dist"]).resolve() == (home / "distribution").resolve()
    assert not (elsewhere / "distribution").exists()


def test_missing_hermes_home_is_an_error_not_a_cwd_fallback(tmp_path):
    completed = _read_store(tmp_path / "elsewhere", home=None, dist=None)
    assert completed.returncode != 0
    assert "HERMES_HOME" in completed.stderr


def test_explicit_data_dir_still_wins(tmp_path):
    home = tmp_path / "home"
    custom = tmp_path / "custom-dist"
    completed = _read_store(tmp_path / "elsewhere", home=str(home), dist=str(custom))
    assert completed.returncode == 0, completed.stderr
    assert Path(json.loads(completed.stdout)["dist"]).resolve() == custom.resolve()
