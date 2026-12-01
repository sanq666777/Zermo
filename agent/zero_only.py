"""识海、心光、双层情绪只给 Zero（default profile）。

导演等命名 profile 不加：不写 ``memories/mood.json``、``memories/heart_light.json``，
召回块也不带“现在”一行，情绪加权不生效。判断只看 home 属于哪个 profile。
"""

from __future__ import annotations

from pathlib import Path


def is_zero(home: str | Path | None = None) -> bool:
    try:
        from hermes_constants import get_hermes_home, profile_name_for_home

        name = profile_name_for_home(home if home is not None else get_hermes_home())
        # None = an isolated/unknown home (exams, tests), which is still the default Zero;
        # only a named profile (director, …) opts out.
        return name in (None, "default")
    except Exception:
        return False


__all__ = ["is_zero"]
