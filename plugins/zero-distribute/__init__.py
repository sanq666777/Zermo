"""zero-distribute — Hermes 自己的分发后端（账号 / 登录 / 发布）。

不再连旧的 Zero 服务。插件在第一次调用时拉起同目录 service/server.js
（Node + Playwright + Hermes 自带 Chromium），账号、cookie、localStorage 和发布
任务都存在 HERMES_HOME/distribution 下。

安全：
- 默认 dryRun；不传 dryRun=false 一律演练。
- 真发必须 confirmPublish=true 且 confirmText="确认发布"，且 dryRun=false；
  缺一个都强制演练，并在结果里说明。
- 演练现在会在真浏览器里验证登录态，不只看 cookie。
"""

from __future__ import annotations

import atexit
import glob
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

CONFIRM_TEXT = "确认发布"
PLUGIN_DIR = Path(__file__).resolve().parent
SERVICE_DIR = PLUGIN_DIR / "service"
SERVER_JS = SERVICE_DIR / "server.js"
PORT = int(os.environ.get("HERMES_DIST_PORT") or 3781)
BASE = f"http://127.0.0.1:{PORT}"

_start_lock = threading.Lock()
_process: subprocess.Popen | None = None


def _stop_service() -> None:
    """Stop only the service this process started.

    A service that was reused belongs to another process (the live app); it must survive.
    Without this, an examiner attempt leaves a detached node service holding files in the
    temporary home, so the attempt directory can never be deleted.
    """
    proc = _process
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    except OSError:
        pass


atexit.register(_stop_service)


def _bundled_node() -> str | None:
    """The node that ships beside this Python, not whatever PATH happens to hold.

    Portable layouts put the runtime at ``agent-payload/venv/Scripts/python.exe``
    and node at ``agent-payload/tools/node-*/node.exe``. A target machine with no
    node on PATH must still start the distribution service.
    """
    for parent in Path(sys.executable).resolve().parents:
        if parent.name != "agent-payload":
            continue
        for pattern in ("tools/node-*/node.exe", "tools/node-*/bin/node"):
            found = sorted(glob.glob(str(parent / pattern)))
            if found:
                return found[-1]
        return None
    return None


def _node_exe() -> str | None:
    env = os.environ.get("HERMES_NODE")
    if env and Path(env).is_file():
        return env
    home = Path(get_hermes_home())
    for pattern in ("tools/node-*/node.exe", "tools/node-*/bin/node"):
        found = sorted(glob.glob(str(home / pattern)))
        if found:
            return found[-1]
    bundled = _bundled_node()
    if bundled:
        return bundled
    return shutil.which("node")


def _health(timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(BASE + "/health", timeout=timeout) as res:
            return json.loads(res.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _chromium_in(tools_dir: Path) -> str:
    for entry in sorted(tools_dir.glob("chromium-*")):
        for sub in ("chrome-win64/chrome.exe", "chrome-win/chrome.exe"):
            exe = entry / sub
            if exe.is_file():
                return str(exe)
    return ""


def _bundled_browser_env() -> dict[str, str]:
    """Chromium 和 Playwright 的实际位置。

    便携包把 Chromium 放在 agent-payload/tools/chromium-*，Playwright 的 JS 包
    随插件放在 service/vendor/playwright-core；两者都不在 HERMES_HOME 下，
    service 自己按 home 路径找不到，这里解析好再交给它。
    """
    found: dict[str, str] = {}
    if not os.environ.get("HERMES_CHROMIUM"):
        candidate = _chromium_in(Path(get_hermes_home()) / "tools")
        if not candidate:
            exe = Path(sys.executable).resolve()
            tools_dir = exe.parent.parent  # .../agent-payload/tools/python-*/python.exe
            if tools_dir.name == "tools":
                candidate = _chromium_in(tools_dir)
        if candidate:
            found["HERMES_CHROMIUM"] = candidate
    vendor = SERVICE_DIR / "vendor" / "playwright-core"
    if not os.environ.get("HERMES_PLAYWRIGHT") and (vendor / "package.json").is_file():
        found["HERMES_PLAYWRIGHT"] = str(vendor)
    return found


_last_error = ""
_autostart_started = False
_autostart_lock = threading.Lock()
_DEFAULT_MARKERS = ("config.yaml", "SOUL.md", "memories")


def _is_default_profile() -> bool:
    """Only the launch/default profile owns the publish service.

    A named profile has its own ``profiles/<name>`` identity; starting a second
    Node service there would take over the shared port and write into the wrong
    distribution home.
    """
    from hermes_constants import get_default_hermes_root

    home = Path(get_hermes_home()).resolve(strict=False)
    root = Path(get_default_hermes_root()).resolve(strict=False)
    if home == root:
        return True
    # A portable default home can carry the default identity outside USERPROFILE.
    return any((home / marker).exists() for marker in _DEFAULT_MARKERS) and "profiles" not in home.parts[-2:]


def _autostart_service() -> None:
    """Warm the service off the startup path: failure is logged, never raised."""
    global _autostart_started
    with _autostart_lock:
        if _autostart_started:
            return
        _autostart_started = True
    if not _is_default_profile():
        logger.info("[dist-home] autostart skipped (named profile)")
        return
    try:
        if _health() is None:
            info = _ensure_service(timeout=10.0)
            if info is None:
                logger.error("[dist-home] autostart failed url=%s error=%s", BASE, _last_error or "unknown")
                return
        logger.info("[dist-home] autostart ok url=%s data=%s", BASE, _expected_dist())
    except Exception as exc:
        logger.error("[dist-home] autostart failed url=%s error=%s", BASE, exc)


def _expected_dist() -> Path:
    """Resolve the distribution data directory for this installation.

    Named profiles (``<root>/profiles/<name>``) share the installation root's
    single publish service on ``HERMES_DIST_PORT`` instead of spawning a second
    conflicting service; standalone or test homes keep their own directory.
    """
    home = Path(get_hermes_home()).resolve(strict=False)
    if home.parent.name == "profiles" and home.parent.parent != home.parent:
        return (home.parent.parent / "distribution").resolve(strict=False)
    return (home / "distribution").resolve(strict=False)


def _accept_service(info: dict) -> bool:
    """端口上的服务必须属于当前 home，否则不能复用（否则任务会写进别的 home）。"""
    global _last_error
    actual = str(info.get("data") or "")
    expected = _expected_dist()
    if actual and Path(actual).resolve() != expected:
        _last_error = f"分发服务属于另一个 home（{actual}），不是 {expected}；不复用，请换 HERMES_DIST_PORT。"
        logger.error("[dist-home] mismatch service_data=%s expected=%s", actual, expected)
        return False
    logger.info("[dist-home] data=%s", actual or expected)
    return True


def _ensure_service(timeout: float = 25.0) -> dict | None:
    global _process, _last_error
    _last_error = ""
    info = _health()
    if info and _accept_service(info):
        return info
    with _start_lock:
        info = _health()
        if info and _accept_service(info):
            return info
        if info:
            return None
        node = _node_exe()
        if not node:
            logger.error("zero-distribute: 找不到 node（HERMES_NODE 或 %s/tools/node-*）", get_hermes_home())
            return None
        if not SERVER_JS.is_file():
            logger.error("zero-distribute: 缺少 %s", SERVER_JS)
            return None
        home = Path(get_hermes_home())
        dist = home / "distribution"
        log_path = dist / "service-boot.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        # service 只认显式传入的 HERMES_DIST_DATA；这里把 Python 侧解析好的 home 和
        # 数据目录一起传下去，免得它按插件位置或当前工作目录去拼。
        env["HERMES_HOME"] = str(home)
        env["HERMES_DIST_DATA"] = str(dist)
        env["HERMES_DIST_PORT"] = str(PORT)
        for key, value in _bundled_browser_env().items():
            env.setdefault(key, value)
        try:
            with open(log_path, "a", encoding="utf-8") as log_file:
                _process = subprocess.Popen(
                    [node, str(SERVER_JS)],
                    cwd=str(SERVICE_DIR),
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=log_file,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
        except Exception as exc:
            logger.error("zero-distribute: 启动服务失败 %s", exc)
            return None
        deadline = time.time() + timeout
        while time.time() < deadline:
            info = _health()
            if info:
                if not _accept_service(info):
                    return None
                logger.info("zero-distribute service ready (%s)", info.get("version"))
                return info
            if _process.poll() is not None:
                logger.error("zero-distribute service exited code=%s (see %s)", _process.returncode, log_path)
                return None
            time.sleep(0.5)
        return None


def _request(path: str, method: str = "GET", payload: dict | None = None, timeout: float = 120.0) -> dict:
    if _ensure_service() is None:
        return {
            "ok": False,
            "error": _last_error or "分发服务没起来（node 或 Playwright 不可用）。看 HERMES_HOME/distribution/service-boot.log。",
        }
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else {"ok": True}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"ok": False, "error": raw[:500] or str(exc)}
        body.setdefault("httpStatus", exc.code)
        return body
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"连不上分发服务 {BASE}：{exc.reason}"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


def _schema(name: str, description: str, properties: dict, required=None) -> dict:
    params: dict = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    params["additionalProperties"] = False
    return {"name": name, "description": description, "parameters": params}


CHANNELS_SCHEMA = _schema(
    "zero_channels",
    "查看分发账号：平台、昵称、是否真的登录（会开无头浏览器验证）、最近发布任务。"
    "发布前先看这个拿 accountId；掉线的账号要先 zero_login 重新扫码。",
    {"includeStatus": {"type": "boolean", "description": "是否真浏览器验证登录态，默认 true。"}},
)

PUBLISH_SCHEMA = _schema(
    "zero_publish",
    "把一条视频发到接管的平台账号。默认 dryRun（只演练：验证登录、文案、视频，不上传）。"
    "只有主人本轮明确说可以真发时，才允许同时传 dryRun=false、confirmPublish=true、"
    "confirmText='确认发布'；缺一个都会强制演练。返回 jobId，用 zero_publish_status 查进度。"
    "直连只支持直接发布；草稿、视频号仅自己可见/朋友可见暂不支持。",
    {
        "videoPath": _str("本地视频绝对路径，必须存在。"),
        "title": _str("标题。各平台按自己的上限截断（抖音30/视频号16/小红书20）。"),
        "description": _str("简介；不填就用标题。"),
        "tags": _str("话题，空格或逗号分隔，可带 #。"),
        "accountIds": {"type": "array", "items": {"type": "string"},
                       "description": "发到哪些账号，用 zero_channels 返回的 accountId。"},
        "platforms": {"type": "array",
                      "items": {"type": "string", "enum": ["douyin", "wechat_channels", "xiaohongshu"]},
                      "description": "不指定账号时，按平台发给该平台全部账号。"},
        "mode": {"type": "string", "enum": ["publish", "draft"],
                 "description": "publish=直接发布（直连只支持这个）。"},
        "visibility": {"type": "string", "enum": ["public", "friends", "private"],
                       "description": "谁可以看，默认 public（视频号直连只支持 public）。"},
        "allowDownload": {"type": "boolean", "description": "是否允许保存，默认 true。"},
        "coverPath": _str("封面图绝对路径，可选；不填就从视频首帧抽。"),
        "perPlatform": {"type": "object",
                        "description": "按平台覆盖文案，例如 {\"xiaohongshu\":{\"title\":\"...\",\"tags\":[\"...\"]}}。"},
        "dryRun": {"type": "boolean", "description": "默认 true。传 false 才可能真发。"},
        "confirmPublish": {"type": "boolean", "description": "真发确认，默认 false。"},
        "confirmText": _str("真发时必须精确等于“确认发布”。"),
    },
    required=["videoPath", "title"],
)

STATUS_SCHEMA = _schema(
    "zero_publish_status",
    "查发布任务进度。给 jobId 查一条；不给就列最近 10 条。",
    {"jobId": _str("发布任务 id，可空。")},
)

LOGIN_SCHEMA = _schema(
    "zero_login",
    "给账号打开登录窗口（真浏览器，可扫码）。立即返回 loginId；用户扫完码后用 zero_login_status 查结果。",
    {
        "accountId": _str("zero_channels 返回的 accountId。"),
        "waitSeconds": {"type": "integer", "description": "最多同步等几秒（0-120），默认 0 立即返回。"},
    },
    required=["accountId"],
)

LOGIN_STATUS_SCHEMA = _schema(
    "zero_login_status",
    "查扫码登录结果。waiting=窗口还开着等扫码；done=登录成功；failed=超时或失败。",
    {"loginId": _str("zero_login 返回的 loginId。")},
    required=["loginId"],
)

LOGOUT_SCHEMA = _schema(
    "zero_logout",
    "退出某个账号：删掉它的 cookie 和登录数据，下次要重新扫码。",
    {"accountId": _str("账号 id。")},
    required=["accountId"],
)

ADD_SCHEMA = _schema(
    "zero_account_add",
    "新增一个平台账号位，之后用 zero_login 扫码登录。平台：douyin / wechat_channels / xiaohongshu。",
    {
        "platform": {"type": "string", "enum": ["douyin", "wechat_channels", "xiaohongshu"]},
        "name": _str("账号备注名，可空。"),
    },
    required=["platform"],
)

HEALTH_SCHEMA = _schema(
    "zero_direct_health",
    "只读自检某个账号的直连通道（登录态 + 平台接口连通），不上传、不发布。维护和排错用。",
    {"accountId": _str("账号 id。")},
    required=["accountId"],
)


def handle_channels(args: dict[str, Any], **_kw) -> str:
    deep = args.get("includeStatus") is not False
    res = _request("/accounts?status=" + ("deep" if deep else "shallow"), timeout=180.0)
    jobs = _request("/jobs?limit=5")
    accounts = [
        {
            "id": a.get("id"),
            "platform": a.get("platform"),
            "name": a.get("name"),
            "nickname": a.get("nickname") or "",
            "loggedIn": bool(a.get("loggedIn")),
            "error": a.get("error") or "",
        }
        for a in (res.get("accounts") or [])
    ]
    return json.dumps(
        {
            "ok": bool(res.get("ok")),
            "accounts": accounts,
            "recentJobs": [
                {"jobId": j.get("jobId"), "state": j.get("state"), "dryRun": j.get("dryRun"),
                 "createdAt": j.get("createdAt")}
                for j in (jobs.get("jobs") or [])
            ],
            **({"error": res["error"]} if res.get("error") else {}),
        },
        ensure_ascii=False,
        indent=2,
    )


def handle_publish(args: dict[str, Any], **_kw) -> str:
    want_real = args.get("dryRun") is False
    confirm = args.get("confirmPublish") is True
    confirm_text = str(args.get("confirmText") or "").strip()
    real = want_real and confirm and confirm_text == CONFIRM_TEXT
    forced = ""
    if want_real and not real:
        forced = "没有同时给出 confirmPublish=true、confirmText=确认发布，本次强制演练。"

    payload: dict[str, Any] = {
        "videoPath": str(args.get("videoPath") or ""),
        "title": str(args.get("title") or ""),
        "description": str(args.get("description") or ""),
        "tags": args.get("tags") or "",
        "mode": "publish",
        "visibility": args.get("visibility") or "public",
        "allowDownload": args.get("allowDownload") is not False,
        "dryRun": not real,
        "confirmPublish": real,
        "confirmText": CONFIRM_TEXT if real else "",
    }
    for key in ("accountIds", "platforms", "perPlatform", "coverPath"):
        val = args.get(key)
        if val not in (None, "", [], {}):
            payload[key] = val

    res = _request("/publish", "POST", payload, timeout=300.0)
    out: dict[str, Any] = {
        "ok": bool(res.get("ok")),
        "requestedRealPublish": want_real,
        "dryRun": bool(res.get("job", {}).get("dryRun", True)),
        "forcedDryRun": forced,
    }
    if res.get("job"):
        out["job"] = res["job"]
    if res.get("error"):
        out["error"] = res["error"]
    return json.dumps(out, ensure_ascii=False, indent=2)


def handle_status(args: dict[str, Any], **_kw) -> str:
    job_id = str(args.get("jobId") or "").strip()
    if job_id:
        res = _request("/job?id=" + urllib.parse.quote(job_id))
    else:
        res = _request("/jobs?limit=10")
    return json.dumps(res, ensure_ascii=False, indent=2)


def handle_login(args: dict[str, Any], **_kw) -> str:
    account_id = str(args.get("accountId") or "").strip()
    if not account_id:
        return json.dumps({"ok": False, "error": "需要 accountId"}, ensure_ascii=False)
    wait = max(0, min(120, int(args.get("waitSeconds") or 0)))
    res = _request("/login/start", "POST", {"id": account_id, "timeoutMs": 300000})
    if not res.get("ok"):
        return json.dumps(res, ensure_ascii=False, indent=2)
    out = {
        "ok": True,
        "loginId": res.get("loginId"),
        "state": res.get("state"),
        "account": res.get("account"),
        "message": "登录窗口已打开。扫码完成后用 zero_login_status 查结果。",
    }
    if wait:
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(2)
            st = _request("/login/status?loginId=" + urllib.parse.quote(str(res.get("loginId"))))
            out["state"] = st.get("state")
            if st.get("state") in ("done", "failed"):
                out["result"] = st.get("result")
                break
    return json.dumps(out, ensure_ascii=False, indent=2)


def handle_login_status(args: dict[str, Any], **_kw) -> str:
    login_id = str(args.get("loginId") or "").strip()
    if not login_id:
        return json.dumps({"ok": False, "error": "需要 loginId"}, ensure_ascii=False)
    return json.dumps(
        _request("/login/status?loginId=" + urllib.parse.quote(login_id)),
        ensure_ascii=False,
        indent=2,
    )


def handle_logout(args: dict[str, Any], **_kw) -> str:
    account_id = str(args.get("accountId") or "").strip()
    return json.dumps(_request("/logout", "POST", {"id": account_id}), ensure_ascii=False, indent=2)


def handle_add(args: dict[str, Any], **_kw) -> str:
    return json.dumps(
        _request("/accounts/add", "POST", {"platform": args.get("platform"), "name": args.get("name")}),
        ensure_ascii=False,
        indent=2,
    )


def handle_health(args: dict[str, Any], **_kw) -> str:
    account_id = str(args.get("accountId") or "").strip()
    return json.dumps(
        _request("/direct-health", "POST", {"id": account_id}, timeout=180.0),
        ensure_ascii=False,
        indent=2,
    )


_TOOLS = (
    ("zero_channels", CHANNELS_SCHEMA, handle_channels, "📡"),
    ("zero_publish", PUBLISH_SCHEMA, handle_publish, "🚀"),
    ("zero_publish_status", STATUS_SCHEMA, handle_status, "📋"),
    ("zero_login", LOGIN_SCHEMA, handle_login, "🔑"),
    ("zero_login_status", LOGIN_STATUS_SCHEMA, handle_login_status, "⏳"),
    ("zero_logout", LOGOUT_SCHEMA, handle_logout, "🚪"),
    ("zero_account_add", ADD_SCHEMA, handle_add, "➕"),
    ("zero_direct_health", HEALTH_SCHEMA, handle_health, "🩺"),
)


def register(ctx) -> None:
    for name, schema, handler, emoji in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset="zero_distribute",
            schema=schema,
            handler=handler,
            description=schema["description"],
            emoji=emoji,
        )
    logger.info("zero-distribute plugin ready (service=%s)", BASE)
    threading.Thread(target=_autostart_service, name="zero-distribute-autostart", daemon=True).start()
