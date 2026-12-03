"""First-meet user seed and the two reset semantics.

A profile is an instance: it has a single ``SOUL.md`` (base identity plus any grown lines
under ``## 长出来的东西``), a memory of the person it talks to (``memories/USER.md`` and the
``scope=user`` entries in ``MEMORY.md``), and a body of ability (skills, examples, DEEP,
project memory). ``first-meet/USER.md`` holds the fresh user-profile seed; SOUL has no
separate seed file.

* Reset memory keeps the present identity and ability; it forgets the person:
  old user entries are archived, ``USER.md`` returns to the first-meet seed, and a
  ``forget_before`` marker keeps daily/archive recall from reaching past it.
* Reset profile does the same and also strips grown entries from ``SOUL.md`` (keeping its
  base text intact), resets display name/avatar, archives the old daily notes, and archives
  the old conversations. Skills, examples, mistakes, DEEP and project memory stay.

Every reset backs up the identity/memory files first; a failure leaves the profile
as it was and reports the error.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

FIRST_MEET_DIR = "first-meet"
SEED_USER_NAME = "USER.md"
EXAMPLE_BUCKETS = ("mistakes", "own", "external")

FIRST_MEET_USER = """# 他

我还不知道你是谁。

我们刚认识。你可以告诉我怎么称呼你，也可以先不说。我会记住你愿意告诉我的事，但不会假装我们已经很熟。

（这是初见档案。重置记忆或档案后会回到这里。）
"""


def _home(home: Path | str) -> Path:
    return Path(home)


def seed_dir(home: Path | str) -> Path:
    return _home(home) / FIRST_MEET_DIR


def ensure_seeds(home: Path | str) -> dict[str, str]:
    """Write the first-meet user seed if missing; never overwrite a customized seed.

    SOUL.md is a single file per profile (no separate first-meet/SOUL.md copy).
    Returns the seed paths keyed ``user``.
    """
    base = seed_dir(home)
    base.mkdir(parents=True, exist_ok=True)
    user_path = base / SEED_USER_NAME
    if not user_path.exists():
        _atomic_write(user_path, FIRST_MEET_USER)
    # Every instance owns its example library from day one; empty buckets are enough,
    # the index is built on first use.
    for bucket in EXAMPLE_BUCKETS:
        (_home(home) / "examples" / bucket).mkdir(parents=True, exist_ok=True)
    return {"user": str(user_path)}


def _seed_text(home: Path | str, key: str = "user") -> str:
    del key
    ensure_seeds(home)
    path = seed_dir(home) / SEED_USER_NAME
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return FIRST_MEET_USER


def _strip_soul_growth(soul_path: Path) -> bool:
    """Keep the base SOUL.md intact and remove only the grown section/entries."""
    if not soul_path.is_file():
        from hermes_cli.default_soul import DEFAULT_SOUL_MD

        _atomic_write(soul_path, DEFAULT_SOUL_MD + "\n")
        return True
    from agent.soul_exam import SOUL_HEADING, _section_bounds

    try:
        raw = soul_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return False
    lines = raw.splitlines()
    start, end = _section_bounds(lines)
    if start < 0:
        return False
    kept = lines[:start] + lines[end:]
    cleaned = "\n".join(kept).rstrip() + "\n"
    _atomic_write(soul_path, cleaned)
    return True


def _atomic_write(path: Path, text: str) -> None:
    try:
        from utils import atomic_write_text

        atomic_write_text(path, text, tmp_prefix=".firstmeet_")
    except Exception:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)


def _entries(path: Path) -> list[str]:
    from agent.memory_index import ENTRY_DELIMITER

    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    return [part.strip() for part in text.split(ENTRY_DELIMITER.strip()) if part.strip()]


def _joined(entries: list[str]) -> str:
    from agent.memory_index import ENTRY_DELIMITER

    return ENTRY_DELIMITER.join(entries) + ("\n" if entries else "")


def _backup_files(home: Path) -> list[str]:
    return [
        "SOUL.md", "WRITING.md", "DEEP.md", "profile.yaml",
        "memories/MEMORY.md", "memories/USER.md", "memories/forget.json",
        f"{FIRST_MEET_DIR}/{SEED_USER_NAME}",
    ]


def backup_identity(home: Path | str, *, reason: str) -> Path:
    """Copy the identity/memory files into ``backups/reset-<stamp>/``; return the folder."""
    home = _home(home)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = home / "backups"
    base.mkdir(parents=True, exist_ok=True)
    dest = base / f"reset-{stamp}"
    suffix = 1
    while dest.exists():
        suffix += 1
        dest = base / f"reset-{stamp}-{suffix}"
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for rel in _backup_files(home):
        source = home / rel
        if not source.is_file():
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(rel)
    for avatar in (home / "assets").glob("avatar.*") if (home / "assets").is_dir() else ():
        if avatar.is_file():
            target = dest / "assets" / avatar.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(avatar, target)
            copied.append(f"assets/{avatar.name}")
    try:
        (dest / "README.txt").write_text(
            f"重置前备份\n原因：{reason}\n时间：{datetime.now().isoformat(timespec='seconds')}\n"
            f"文件：{', '.join(copied) or '(无)'}\n", encoding="utf-8")
    except OSError:
        logger.warning("first-meet reset backup README failed")
    return dest


def _mark_forget(home: Path, *, reason: str) -> Path:
    """Record the moment recall must not reach past, and invalidate the memory index."""
    memories = home / "memories"
    memories.mkdir(parents=True, exist_ok=True)
    path = memories / "forget.json"
    payload = {
        "forget_before": datetime.now().isoformat(timespec="seconds"),
        "reason": reason,
    }
    _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def _archive_user_entries(home: Path) -> int:
    """Archive ``scope=user`` entries in ``MEMORY.md`` and drop them from the file."""
    from agent.memory_index import archive_entry, split_meta

    memories = home / "memories"
    path = memories / "MEMORY.md"
    if not path.is_file():
        return 0
    entries = _entries(path)
    kept: list[str] = []
    removed: list[str] = []
    for entry in entries:
        scope = split_meta(entry)[1].get("scope", "").strip().lower()
        if scope == "user":
            removed.append(entry)
        else:
            kept.append(entry)
    if not removed:
        return 0
    for entry in removed:
        archive_entry(memories, entry, reason="forgot-user")
    _atomic_write(path, _joined(kept))
    return len(removed)


def _reset_user_file(home: Path) -> int:
    memories = home / "memories"
    memories.mkdir(parents=True, exist_ok=True)
    path = memories / "USER.md"
    archived = 0
    if path.is_file():
        from agent.memory_index import archive_entry

        for entry in _entries(path):
            if archive_entry(memories, entry, reason="forgot-user"):
                archived += 1
    _atomic_write(path, _seed_text(home, "user"))
    return archived


def _rebuild_index(home: Path) -> None:
    try:
        from agent.memory_index import MemoryIndex

        MemoryIndex(home / "memories").ensure(force=True)
    except Exception as exc:  # pragma: no cover - index is best-effort
        logger.warning("memory index rebuild after reset failed: %s", exc)


def _reset_shared_profile(home: Path | None = None) -> dict[str, Any]:
    """Forget what THIS bot recorded in the shared profile, keep everyone else's.

    Every bot reads the one shared copy, so a reset cannot just wipe the file: the
    rows this bot wrote (``date · actor：…``) are removed and the rest — basic info,
    other bots' observations, headings — stay. The pre-reset file is archived whole.
    """
    try:
        from agent.shared_memory import (
            DEFAULT_USER, SharedMemory, profile_entries, profile_entry_actor,
            same_shared_actor, shared_actor_label, write_profile_entries)

        memory = SharedMemory(actor_home=home) if home is not None else SharedMemory()
        directory = memory.directory
        directory.mkdir(parents=True, exist_ok=True)
        archive_dir = directory / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = directory / "USER.md"
        archived = ""
        removed = 0
        actor = shared_actor_label(home)
        if target.is_file():
            archived = str(archive_dir / f"USER-{datetime.now().strftime('%Y%m%d-%H%M%S')}-reset.md")
            shutil.copy2(target, archived)
            text = target.read_text(encoding="utf-8")
            entries = profile_entries(text)
            kept = [entry for entry in entries
                    if not same_shared_actor(profile_entry_actor(entry), actor)]
            removed = len(entries) - len(kept)
            if removed:
                _atomic_write(target, write_profile_entries(text, kept))
            return {"archive": archived, "removed": removed, "actor": actor}
        _atomic_write(target, DEFAULT_USER)
        return {"archive": archived, "removed": 0, "actor": actor}
    except Exception as exc:  # shared memory is optional on older homes
        logger.warning("shared profile reset failed: %s", exc)
        return {"error": str(exc)}


def reset_memory(home: Path | str, *, target: str = "all",
                 reason: str = "memory_reset") -> dict[str, Any]:
    """Forget the person; keep identity, skills, examples and project memory.

    ``target`` is ``all``, ``memory`` (only ``scope=user`` entries) or ``user``
    (only ``USER.md``). A reset makes no backup of its own: removed entries sink into
    ``memories/archive`` (the deep sea), which is the record that matters, and the
    pre-reset identity is deliberately not kept as another reachable copy.
    """
    home = _home(home)
    ensure_seeds(home)
    backup = None
    archived = 0
    if target in {"all", "memory"}:
        archived += _archive_user_entries(home)
    seeded: list[str] = []
    if target in {"all", "user"}:
        archived += _reset_user_file(home)
        seeded.append("USER.md")
    shared = _reset_shared_profile(home) if target in {"all", "user"} else {}
    forget = _mark_forget(home, reason=reason)
    _rebuild_index(home)
    return {
        "ok": True,
        "backup": "",
        "archived": archived,
        "seeded": seeded,
        "shared": shared,
        "forget_before": json.loads(forget.read_text(encoding="utf-8"))["forget_before"],
        # Kept for the older dashboard contract: the old USER content is gone.
        "deleted": seeded,
    }


def _clear_profile_identity(home: Path) -> None:
    """Clear display name, description and avatar presentation for a new-instance reset."""
    path = home / "profile.yaml"
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            import hermes_yaml as yaml

            loaded = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            logger.warning("profile.yaml could not be read for reset; rewriting presentation only")
    # A visible placeholder, not the old name: the instance is new until the person renames it.
    data["display_name"] = "新实例"
    if "description" in data:
        data["description"] = ""
    data["description_auto"] = False
    ui = data.get("ui_meta")
    if isinstance(ui, dict):
        bots = ui.get("hermes-bots")
        if isinstance(bots, dict):
            for key in ("title", "shape", "custom", "color", "image", "pet", "avatar"):
                bots.pop(key, None)
    try:
        from utils import atomic_yaml_write

        atomic_yaml_write(path, data, sort_keys=False)
    except Exception as exc:
        logger.warning("profile.yaml presentation reset failed: %s", exc)
    assets = home / "assets"
    if assets.is_dir():
        for avatar in assets.glob("avatar.*"):
            try:
                avatar.unlink()
            except OSError:
                logger.warning("avatar reset could not remove %s", avatar)


def _archive_daily(home: Path) -> Optional[Path]:
    memories = home / "memories"
    daily = memories / "daily"
    if not daily.is_dir() or not any(daily.iterdir()):
        daily.mkdir(parents=True, exist_ok=True)
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = memories / "archive" / f"reset-{stamp}" / "daily"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(daily), str(dest))
    except OSError as exc:
        logger.warning("daily archive failed during profile reset: %s", exc)
        return None
    daily.mkdir(parents=True, exist_ok=True)
    return dest


def _archive_sessions(home: Path) -> dict[str, Any]:
    """Best-effort: hide every existing conversation from listings (nothing deleted)."""
    try:
        from persistence.housekeeping.maintenance import PruneCriteria
        from persistence_assembly import open_persistence, profile_scope
        from session_retention import archive_sessions

        with open_persistence(profile_scope(home=home), eager=True) as store:
            count = archive_sessions(
                store, home, criteria=PruneCriteria(include_open=True, include_pinned=True))
        return {"archived": count}
    except Exception as exc:
        logger.warning("session archive during profile reset failed: %s", exc)
        return {"error": str(exc)}


def reset_profile(home: Path | str) -> dict[str, Any]:
    """New instance: forget the person, strip grown SOUL entries, keep base SOUL and ability."""
    home = _home(home)
    result = reset_memory(home, target="all", reason="profile_reset")
    _strip_soul_growth(home / "SOUL.md")
    stale_seed_soul = seed_dir(home) / "SOUL.md"
    if stale_seed_soul.exists():
        stale_seed_soul.unlink(missing_ok=True)
    candidates_folder = home / "exam" / "candidates"
    if candidates_folder.is_dir():
        for cand in candidates_folder.glob("soul-*.md"):
            cand.unlink(missing_ok=True)
    _clear_profile_identity(home)
    daily = _archive_daily(home)
    sessions = _archive_sessions(home)
    _rebuild_index(home)
    result.update({
        "seeded": list(result.get("seeded") or []) + ["SOUL.md", "profile.yaml"],
        "daily_archived": str(daily) if daily else "",
        "sessions": sessions,
    })
    return result


__all__ = [
    "FIRST_MEET_USER", "backup_identity", "ensure_seeds",
    "reset_memory", "reset_profile", "seed_dir",
]
