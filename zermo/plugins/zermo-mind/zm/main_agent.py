"""Which home gets zermo-mind's personal layers (mood, heart light), and test-run detection.

Zermo now has one main agent, Hermes, in the default profile. Mood and heart light belong to it;
the comic bots and other named profiles do not get them unless ``zermo_mind.personal: true`` is
set in their config.yaml.
"""

from __future__ import annotations

import os
from pathlib import Path

_NO_LEARN_MARKERS = ("/hermes-acceptance", "/acceptance-home", "/batch-verify", "/zermo-eval-")


def is_zero(home: str | Path | None = None) -> bool:
    """True for the main agent's home (kept under the old name the ported modules call)."""
    try:
        from hermes_constants import get_hermes_home, profile_name_for_home

        target = Path(home) if home is not None else Path(get_hermes_home())
        if profile_name_for_home(target) == "default":
            return True
        return _personal_opt_in(target)
    except Exception:
        return False


def _personal_opt_in(home: Path) -> bool:
    try:
        import yaml

        data = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")) or {}
        block = data.get("zermo_mind") or {}
        return bool(isinstance(block, dict) and block.get("personal"))
    except Exception:
        return False


def learning_disabled(user_text: str = "") -> bool:
    """True for test runs: ``HERMES_NO_LEARN=1``, an acceptance home, or a ``[测试]`` ask."""
    if os.environ.get("HERMES_NO_LEARN", "").strip().lower() in {"1", "true", "yes"}:
        return True
    home = os.environ.get("HERMES_HOME", "")
    if any(marker in home.replace("\\", "/").lower() for marker in _NO_LEARN_MARKERS):
        return True
    return (user_text or "").strip().startswith("[测试]")
