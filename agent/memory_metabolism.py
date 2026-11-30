"""DEEP.md rules + the sleep consolidation engine (Phase 5 core).

The deep-sea plugin is no longer the forgetting system: ``DEEP.md`` states the rules
and this module executes them against the Markdown files that are the truth.

A sleep run:

1. backs up ``MEMORY.md`` / ``USER.md`` / ``DEEP.md`` before touching anything;
2. merges near-duplicate entries (the newer/higher-weight wording wins, the other
   is archived with a reason), and demotes the weakest non-protected entries when a
   file is over its character cap;
3. retires ``memories/daily`` notes older than the configured window and compresses
   old monthly archives into ``memories/archive/deep/*.gz`` (kept, never deleted);
4. rebuilds ``memories/index.db`` and appends a human-readable report.

It is deterministic: no model call is required, so a broken provider can never
silently rewrite someone's memories. Every removal leaves one line in the archive.
"""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import re
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

from agent.memory_index import (
    ENTRY_DELIMITER, MemoryIndex, archive_entry, entry_kind,
    find_conflict, is_protected, split_meta,
)

logger = logging.getLogger(__name__)

DEFAULTS: dict[str, int] = {
    "memory_chars": 2200,
    "user_chars": 1375,
    "entry_chars": 400,
    "daily_retention_days": 90,
    "archive_retention_years": 2,
    "backup_keep": 5,
}

_KIND_SCORE = {"correction": 2.0, "preference": 1.5, "decision": 1.4,
               "relationship": 1.3, "method": 1.2, "fact": 1.0,
               "event": 0.9, "routine": 0.8}
_DATE_RE = re.compile(r"\[?(\d{4}-\d{2}-\d{2})\]?")


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def read_rules(home: Path) -> dict[str, int]:
    """Parse the numeric limits in ``DEEP.md``; missing lines keep the defaults."""
    rules = dict(DEFAULTS)
    path = Path(home) / "DEEP.md"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return rules
    patterns = {
        "memory_chars": r"MEMORY\s*(\d+)\s*字",
        "user_chars": r"USER\s*(\d+)\s*字",
        "entry_chars": r"单条\s*(\d+)\s*字",
        "daily_retention_days": r"每日记事保留\s*(\d+)\s*天",
        "archive_retention_years": r"archive\s*保留\s*(\d+)\s*年",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            with suppress(ValueError):
                rules[key] = max(0, int(match.group(1)))
    return rules


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------

def _read_entries(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    return [part.strip() for part in text.split("§") if part.strip()]


def _usage(entries: Iterable[str]) -> int:
    return len(ENTRY_DELIMITER.join(entries))


def _atomic_write(path: Path, text: str) -> None:
    try:
        from utils import atomic_write_text

        atomic_write_text(path, text, tmp_prefix=".mem_")
        return
    except Exception:  # fallback for direct script use
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)


def _gzip_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as handle:
            handle.write(data)


def _entry_date(entry: str) -> Optional[date]:
    body, meta = split_meta(entry)
    stamp = meta.get("t", "")
    if not stamp:
        match = _DATE_RE.match(body)
        stamp = match.group(1) if match else ""
    if not stamp:
        return None
    with suppress(ValueError):
        return datetime.strptime(stamp[:10], "%Y-%m-%d").date()
    return None


def entry_score(entry: str, use_counts: dict[str, int], today: Optional[date] = None) -> float:
    """Higher means keep longer: protected > kind > recently used > recent > short."""
    if is_protected(entry):
        return 100.0
    body = split_meta(entry)[0]
    score = _KIND_SCORE.get(entry_kind(entry), 1.0)
    score += math.log1p(use_counts.get(body, 0)) * 0.35
    when = _entry_date(entry)
    if when:
        age = max(0, ((today or date.today()) - when).days)
        score += max(0.0, 45 - age) / 45.0
    else:
        score += 0.1
    score += 0.2 if len(body) <= 120 else 0.0
    # Tiny tiebreak toward the version carrying more detail.
    score += min(len(body), 400) / 4000.0
    return score


def _load_use_counts(memories: Path) -> dict[str, int]:
    db = memories / "index.db"
    if not db.exists():
        return {}
    try:
        import sqlite3

        conn = sqlite3.connect(str(db), timeout=1.0)
        try:
            rows = conn.execute("SELECT body, use_count FROM entries").fetchall()
        finally:
            conn.close()
    except Exception:
        return {}
    out: dict[str, int] = {}
    for body, count in rows:
        out[split_meta(str(body))[0]] = int(count or 0)
    return out


# ---------------------------------------------------------------------------
# Plan / run
# ---------------------------------------------------------------------------

@dataclass
class TargetPlan:
    target: str
    before: list[str]
    after: list[str]
    archives: list[tuple[str, str, str]] = field(default_factory=list)  # entry, reason, by

    @property
    def changed(self) -> bool:
        return self.after != self.before or bool(self.archives)


class MemoryMetabolism:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.memories = self.home / "memories"
        self.daily = self.memories / "daily"
        self.archive = self.memories / "archive"
        self.deep = self.archive / "deep"
        self.backups = self.memories / "backups"
        self.reports = self.memories / "reports"
        self.state_path = self.memories / "metabolism.json"
        self.rules = read_rules(self.home)

    # -- plans -------------------------------------------------------------
    def _plan_target(self, target: str, *, use_counts: dict[str, int],
                     today: date) -> TargetPlan:
        name = "USER.md" if target == "user" else "MEMORY.md"
        path = self.memories / name
        before = list(dict.fromkeys(_read_entries(path)))
        cap = self.rules["user_chars"] if target == "user" else self.rules["memory_chars"]
        working: list[str] = []
        archives: list[tuple[str, str, str]] = []
        for entry in before:
            conflict = find_conflict(working, entry)
            if conflict is None:
                working.append(entry)
                continue
            old = working[conflict["index"]]
            if conflict["blocked"]:
                # Settled core is never merged away; keep both rather than lose one.
                working.append(entry)
                continue
            if entry_score(entry, use_counts, today) > entry_score(old, use_counts, today):
                archives.append((old, "merged", entry))
                working[conflict["index"]] = entry
            else:
                archives.append((entry, "merged", old))
        while _usage(working) > cap:
            candidates = [(i, e) for i, e in enumerate(working) if not is_protected(e)]
            if not candidates:
                break
            index, entry = min(candidates, key=lambda pair: entry_score(pair[1], use_counts, today))
            archives.append((entry, "over_cap", ""))
            working.pop(index)
        return TargetPlan(target=target, before=before, after=working, archives=archives)

    # -- backup ------------------------------------------------------------
    def backup(self, stamp: Optional[str] = None) -> Optional[Path]:
        stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
        folder = self.backups / stamp
        copied = False
        try:
            for path in (self.home / "DEEP.md", self.memories / "MEMORY.md", self.memories / "USER.md"):
                if path.exists():
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, folder / path.name)
                    copied = True
            self._prune_backups()
            return folder if copied else None
        except OSError as exc:
            logger.warning("memory metabolism backup failed: %s", exc)
            return None

    def _prune_backups(self) -> None:
        keep = self.rules.get("backup_keep", 5)
        runs = sorted((p for p in self.backups.iterdir() if p.is_dir()),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        for old in runs[keep:]:
            shutil.rmtree(old, ignore_errors=True)

    # -- retirement / compression -----------------------------------------
    def _retire_daily(self, today: date, *, dry_run: bool) -> list[str]:
        cutoff = today - timedelta(days=self.rules["daily_retention_days"])
        retired: list[str] = []
        if not self.daily.is_dir():
            return retired
        for path in sorted(self.daily.glob("*.md")):
            with suppress(ValueError):
                when = datetime.strptime(path.stem[:10], "%Y-%m-%d").date()
                if when >= cutoff:
                    continue
                target = self.deep / f"daily-{path.stem}.md.gz"
                retired.append(str(target))
                if dry_run:
                    continue
                _gzip_write(target, path.read_bytes())
                path.unlink()
        return retired

    def _compress_archives(self, today: date, *, dry_run: bool) -> list[str]:
        cutoff = today - timedelta(days=365 * self.rules["archive_retention_years"])
        cutoff_month = (cutoff.year, cutoff.month)
        compressed: list[str] = []
        if not self.archive.is_dir():
            return compressed
        for path in sorted(self.archive.glob("*.md")):
            match = re.match(r"(\d{4})-(\d{2})", path.stem)
            if not match:
                continue
            if (int(match.group(1)), int(match.group(2))) >= cutoff_month:
                continue
            target = self.deep / f"{path.name}.gz"
            compressed.append(str(target))
            if dry_run:
                continue
            _gzip_write(target, path.read_bytes())
            path.unlink()
        return compressed

    # -- report ------------------------------------------------------------
    def _report(self, stats: dict[str, Any]) -> None:
        try:
            self.reports.mkdir(parents=True, exist_ok=True)
            path = self.reports / f"{datetime.now().strftime('%Y-%m-%d')}.md"
            merge = sum(len(p.archives) for p in stats.get("_plans", []))
            lines = [
                f"\n## {datetime.now().strftime('%H:%M:%S')} 睡眠整理",
                f"- 备份：{stats.get('backup') or '无变化，未备份'}",
                f"- 合并/淘汰：{merge} 条（旧条目已进 archive）",
                f"- 每日记事归档：{len(stats.get('daily_retired', []))} 份",
                f"- 旧 archive 压缩：{len(stats.get('archives_compressed', []))} 份",
            ]
            for plan in stats.get("_plans", []):
                lines.append(
                    f"- {plan.target}: {len(plan.before)} → {len(plan.after)} 条，"
                    f"{_usage(plan.after)}/{self.rules['memory_chars' if plan.target == 'memory' else 'user_chars']} 字")
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write("\n".join(lines) + "\n")
            reports = sorted(self.reports.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in reports[30:]:
                with suppress(OSError):
                    old.unlink()
        except OSError as exc:
            logger.debug("memory metabolism report failed: %s", exc)

    def _save_state(self, stats: dict[str, Any]) -> None:
        payload = {
            "last_run_at": time.time(),
            "memory_entries": stats["targets"]["memory"]["entries"],
            "user_entries": stats["targets"]["user"]["entries"],
            "archived": sum(len(p.archives) for p in stats.get("_plans", [])),
        }
        with suppress(OSError):
            self.memories.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def due(self, *, min_hours: float = 20.0) -> bool:
        try:
            last = float(json.loads(self.state_path.read_text(encoding="utf-8")).get("last_run_at") or 0)
        except (OSError, ValueError, TypeError):
            last = 0.0
        return (time.time() - last) >= min_hours * 3600

    # -- entry point -------------------------------------------------------
    def run(self, *, dry_run: bool = False, today: Optional[date] = None) -> dict[str, Any]:
        today = today or date.today()
        use_counts = _load_use_counts(self.memories)
        plans = [self._plan_target("memory", use_counts=use_counts, today=today),
                 self._plan_target("user", use_counts=use_counts, today=today)]
        changed = any(p.changed for p in plans)

        backup = None
        if changed and not dry_run:
            backup = self.backup()

        daily_retired = self._retire_daily(today, dry_run=dry_run)
        archives_compressed = self._compress_archives(today, dry_run=dry_run)

        if not dry_run:
            for plan in plans:
                if not plan.changed:
                    continue
                for entry, reason, by in plan.archives:
                    archive_entry(self.memories, entry, reason=reason, superseded_by=by)
                name = "USER.md" if plan.target == "user" else "MEMORY.md"
                path = self.memories / name
                if plan.after:
                    _atomic_write(path, ENTRY_DELIMITER.join(plan.after))
                elif path.exists():
                    path.write_text("", encoding="utf-8")
            with suppress(Exception):
                MemoryIndex(self.memories).ensure(force=True)

        stats: dict[str, Any] = {
            "ok": True,
            "dry_run": dry_run,
            "backup": str(backup) if backup else None,
            "daily_retired": daily_retired,
            "archives_compressed": archives_compressed,
            "targets": {
                plan.target: {
                    "before": len(plan.before), "after": len(plan.after),
                    "before_chars": _usage(plan.before), "after_chars": _usage(plan.after),
                    "entries": len(plan.after),
                    "archives": len(plan.archives),
                } for plan in plans
            },
            "_plans": plans,
        }
        if not dry_run:
            self._report(stats)
            self._save_state(stats)
        return stats


def run_sleep(home: Optional[Path] = None, *, dry_run: bool = False) -> dict[str, Any]:
    """Run one sleep pass for *home* (defaults to the current HERMES_HOME)."""
    if home is None:
        from hermes_constants import get_hermes_home

        home = get_hermes_home()
    return MemoryMetabolism(Path(home)).run(dry_run=dry_run)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Run the DEEP.md sleep consolidation now.")
    parser.add_argument("--home", default=os.environ.get("HERMES_HOME", ""))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    result = run_sleep(Path(args.home) if args.home else None, dry_run=args.dry_run)
    result.pop("_plans", None)  # dataclasses are internal; keep the CLI output JSON-safe
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["DEFAULTS", "MemoryMetabolism", "entry_score", "read_rules", "run_sleep"]
