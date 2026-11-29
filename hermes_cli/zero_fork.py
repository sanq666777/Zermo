"""Zero 独立发行版的自我保护。

这个仓库是 Zero 的发行版，不是官方 Hermes 的可更新安装：没有 ``origin``，
也没有自动拉取。上游能力由 agent 检查官方仓库后写报告，再由使用者决定是否
挑提交合入，绝不整包覆盖。

``hermes update`` 在这里必须直接拒绝，且在加锁、预检、retarget 之前拒绝：
那些步骤会 stash/切换 checkout，对 Zero 的本地改动有风险。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

MARKER = ".zero-fork"

REFUSAL_MARKER = (
    "这是 Zero 的独立发行版，不使用 `hermes update` 更新。\n"
    "上游改动由 agent 检查官方仓库后报告，再由你决定挑哪些提交；"
    "本地机器人和数据不会被覆盖。"
)

REFUSAL_NO_ORIGIN = (
    "这个仓库没有 `origin` 远端，`hermes update` 无法更新。\n"
    "Zero 发行版的上游改动由 agent 检查官方仓库后报告，由你决定是否加入。"
)


def _has_origin(root: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "remote"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    return "origin" in result.stdout.split()


def zero_fork_refusal(root: Path | str) -> str | None:
    """返回拒绝理由；None 表示允许更新（普通官方安装）。"""
    root = Path(root)
    if (root / MARKER).exists():
        return REFUSAL_MARKER
    if not _has_origin(root):
        return REFUSAL_NO_ORIGIN
    return None
