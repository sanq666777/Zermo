"""Ask the person for a secret through the app's secure card, then store it in ``.env``.

The value never travels through the model: the desktop/TUI callback opens its own
prompt, writes the answer to this profile's ``.env``, and only the variable NAME comes
back here. Messaging surfaces cannot show that card, so they are told to fill it in on
the desktop or in ``.env`` instead.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from tools.registry import registry

logger = logging.getLogger(__name__)

# Env-var shaped, uppercase, long enough to be a real credential name.
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")

REQUEST_SECRET_SCHEMA = {
    "name": "request_secret",
    "description": (
        "Ask the person for a secret through the app's secure card. It accepts a password, "
        "API key, token or cookie; use it whenever a credential is needed but not configured — "
        "never ask them to paste it into chat and never write the value into memory, files, or "
        "a reply. Returns only the variable name it was stored under."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Variable name to store it under, e.g. DOUYIN_PASSWORD (uppercase letters, digits, underscore).",
            },
            "purpose": {
                "type": "string",
                "description": "One plain sentence telling the person what the secret is for; shown on the card.",
            },
        },
        "required": ["name"],
    },
}


def request_secret(name: str = "", purpose: str = "") -> dict[str, Any]:
    """Open the secure capture card; the answer goes straight to ``.env``."""
    name = (name or "").strip()
    logger.info("[secret-card] requested name=%s", name)
    if not _NAME_RE.match(name):
        return {"success": False, "stored_as": name, "message": (
            "变量名要用大写字母、数字和下划线，以字母开头，3-64 位，例如 DOUYIN_PASSWORD。")}
    purpose = " ".join((purpose or "").split())[:200] or f"需要填写 {name}"
    from tools.skills_tool_setup import _capture_required_environment_variables

    result = _capture_required_environment_variables("request_secret", [{
        "name": name,
        "prompt": purpose,
        "help": purpose,
        "required_for": purpose,
    }])
    if result.get("gateway_setup_hint"):
        return {"success": False, "stored_as": name,
                "message": f"请在桌面端或 {name} 对应的 .env 里填写；当前通道不能安全输入密码。"}
    if name in (result.get("missing_names") or []):
        return {"success": False, "stored_as": name,
                "message": "没有拿到值；请在桌面端的密码卡里填写，或写进 .env。"}
    logger.info("[secret-card] stored_as=%s", name)
    return {"success": True, "stored_as": name}


def _handler(args: dict[str, Any], **_kwargs: Any) -> str:
    return json.dumps(
        request_secret(args.get("name", ""), args.get("purpose", "")), ensure_ascii=False)


registry.register(
    name="request_secret",
    toolset="request_secret",
    schema=REQUEST_SECRET_SCHEMA,
    handler=_handler,
    emoji="🔐",
)

__all__ = ["REQUEST_SECRET_SCHEMA", "request_secret"]
