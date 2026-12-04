"""Zermo director's console: a built-in MCP server every agent gets.

The director's console is a local 3D previs stage (the CozyClay studio, run as a separate
program). Its MCP bridge (``scripts/director/bridge.mjs``) is added to every profile's MCP
servers here rather than written into each ``config.yaml``, so Hermes, Zero, every bot the user
creates and the subagents they delegate to (children inherit MCP toolsets) can all stage the
same set. A profile opts out with ``director: {enabled: false}`` in its config, and a native
``mcp_servers.director`` entry replaces this one.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

SERVER_NAME = "director"
_REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE = _REPO_ROOT / "scripts" / "director" / "bridge.mjs"


def _node() -> Optional[str]:
    """The payload's own node when sealed (it meets CozyClay's Node >= 22.19), else PATH's."""
    try:
        from pm.user_facing import _sealed_dirs

        dirs = _sealed_dirs("node")
        if dirs:
            found = shutil.which("node", path=os.pathsep.join(dirs))
            if found:
                return found
    except Exception:
        logger.debug("sealed node lookup failed", exc_info=True)
    return shutil.which("node")


def director_home() -> Path:
    """One studio per computer: the install and its state live under the root home, shared by profiles."""
    from hermes_constants import get_default_hermes_root

    return get_default_hermes_root() / "director"


def _enabled(user_cfg: dict[str, Any]) -> bool:
    # The test suite asserts exact server lists; a real studio has no place there.
    if os.environ.get("HERMES_TEST_ISOLATION") and not os.environ.get("ZERMO_DIRECTOR_IN_TESTS"):
        return False
    section = user_cfg.get("director")
    if isinstance(section, dict) and section.get("enabled") is False:
        return False
    return True


def builtin_director_server(user_cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The stdio entry for the bridge, or None when it is off or cannot run here."""
    if not _enabled(user_cfg) or not BRIDGE.is_file():
        return None
    node = _node()
    if not node:
        logger.info("[director] no node runtime found; director's console tools are unavailable")
        return None
    return {
        "command": node,
        "args": [str(BRIDGE)],
        "env": {"ZERMO_DIRECTOR_HOME": str(director_home())},
        # First use installs the studio (a few hundred MB) and starts it.
        "timeout": 600,
        "connect_timeout": 600,
    }


def add_builtin_director(safe_servers: dict[str, dict], user_cfg: dict[str, Any]) -> None:
    """Merge the director entry into *safe_servers*; a native entry of the same name wins. Never raises."""
    try:
        if SERVER_NAME in safe_servers:
            return
        entry = builtin_director_server(user_cfg)
        if entry is not None:
            safe_servers[SERVER_NAME] = entry
    except Exception:
        logger.debug("Failed to add the built-in director server", exc_info=True)
