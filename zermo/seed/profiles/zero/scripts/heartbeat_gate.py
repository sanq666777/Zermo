"""Zero 心跳的唤醒闸：没配模型时直接跳过，不叫模型、不记 error。

cron 用 ``script`` 跑它：最后一行 ``{"wakeAgent": false}`` 就不唤醒 agent。
跳过时往 ``<home>/logs/heartbeat.log`` 记一行 ``[heartbeat] skipped reason=no_model``。
"""

import json
import os
import re
import sys
from pathlib import Path

home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _model_configured() -> bool:
    if (os.environ.get("HERMES_MODEL") or "").strip():
        return True
    try:
        text = (home / "config.yaml").read_text(encoding="utf-8-sig")
    except OSError:
        return False
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^model:\s*(.*)$", line)
        if not match:
            continue
        if match.group(1).strip().strip("\"'"):
            return True
        for sub in lines[index + 1:]:
            if not sub.strip():
                continue
            if not sub.startswith((" ", "\t")):
                break
            default = re.match(r"^\s+default:\s*(.+)$", sub)
            if default and default.group(1).strip().strip("\"'"):
                return True
    return False


if not _model_configured():
    try:
        log = home / "logs" / "heartbeat.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write("[heartbeat] skipped reason=no_model\n")
    except OSError:
        pass
    print(json.dumps({"wakeAgent": False, "reason": "no_model"}))
    sys.exit(0)

print(json.dumps({"wakeAgent": True}))
