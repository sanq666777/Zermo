"""Zero 发布中心的本地服务 REST 门。

发布页通过 Hermes 自己的 /api/plugins/<id> 命名空间请求这里，只有两件事：
查看健康状态，以及显式触发与插件 register() 相同的后台启动逻辑。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi import APIRouter

_PLUGIN_INIT = Path(__file__).resolve().parents[1] / "__init__.py"
_spec = importlib.util.spec_from_file_location("hermes_dashboard_zero_distribute_service", _PLUGIN_INIT)
assert _spec is not None and _spec.loader is not None
_service = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_service)

router = APIRouter()


@router.get("/health")
def service_health():
    info = _service._health()
    return {"ok": bool(info), "service": info or {}}


@router.post("/ensure")
def service_ensure():
    """Explicit reconnect: start the service if it is down, without blocking startup."""
    _service._autostart_service()
    info = _service._ensure_service(timeout=10.0)
    return {"ok": bool(info), "service": info or {}}
