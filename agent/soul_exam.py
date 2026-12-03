"""Daily slow-channel SOUL evolution: dedup, upper-layer conflict check, merge and notify.

A ``memory`` write to ``soul`` leaves a dated candidate under ``<home>/exam/candidates/``
only after the lesson has already recurred in memory (see ``agent.growth_memory``).
Once a day, when the sleep pass runs, the candidate queue is filtered for near-duplicates
against existing SOUL growth entries and conflicts with the constitution/core rules, then
merged directly into ``SOUL.md`` and reported back so the user is notified whenever SOUL
changes. Candidates accumulate, and the daily merge runs at most once per day.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Optional

from agent import soul_gate

logger = logging.getLogger(__name__)

CANDIDATES_DIRNAME = "candidates"
DAILY_STATE_NAME = "daily-state.json"
SOUL_HEADING = "## 长出来的东西"
SOUL_MAX_ENTRIES = 15


def _home(home: str | Path | None = None) -> Path:
    if home is not None:
        return Path(home)
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def candidates_dir(home: str | Path | None = None) -> Path:
    return _home(home) / "exam" / CANDIDATES_DIRNAME


def candidate_path(home: str | Path | None = None, stamp: str | None = None) -> Path:
    return candidates_dir(home) / f"soul-{stamp or date.today().isoformat()}.md"


def _soul_entry_line(content: str, stamp: str) -> str:
    clean = re.sub(r"^\[?\d{4}-\d{2}-\d{2}\]?\s*", "", (content or "").strip()).strip()
    return f"- [{stamp}] {clean}"


def _soul_has_line(text: str, stamp: str) -> bool:
    start = text.find(SOUL_HEADING)
    section = text[start:] if start >= 0 else ""
    return re.search(rf"\[{re.escape(stamp)}\]", section) is not None


def write_candidate(content: str, *, home: str | Path | None = None,
                    stamp: str | None = None) -> dict[str, Any]:
    """Leave today's soul lesson as a candidate; never touch SOUL.md."""
    base = _home(home)
    stamp = stamp or date.today().isoformat()
    if not content or not content.strip():
        return {"success": False, "error": "性格成长需要一条具体的成长（content）。"}
    soul = base / "SOUL.md"
    if not soul.exists():
        return {"success": False, "error": "没有 SOUL.md，无法写入性格。"}
    if _soul_has_line(soul.read_text(encoding="utf-8-sig"), stamp):
        return {"success": False, "error": "今天已经长过一条了；性格一天最多写一条。"}
    path = candidate_path(base, stamp)
    if path.exists():
        return {"success": False, "error": "今天已经有一条性格候选了；一天最多一条。"}
    path.parent.mkdir(parents=True, exist_ok=True)
    line = _soul_entry_line(content, stamp)
    path.write_text(f"# SOUL 候选 {stamp}\n\n{line}\n", encoding="utf-8")
    return {"success": True, "kind": "personality_candidate", "path": str(path),
            "preview": line.removeprefix(f"- [{stamp}] "),
            "note": "已记为性格候选，等每日整理去重与上层规则核对后并入 SOUL（写入时会通知你）。"}


def pending_candidates(home: str | Path | None = None) -> list[Path]:
    folder = candidates_dir(home)
    return sorted(folder.glob("soul-*.md")) if folder.is_dir() else []


def _candidate_lines(path: Path) -> list[str]:
    lines: list[str] = []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return lines
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("- ["):
            lines.append(line)
        elif line and not line.startswith("#"):
            stamp = path.stem.removeprefix("soul-")
            lines.append(_soul_entry_line(line, stamp))
    return lines


def _section_bounds(lines: list[str]) -> tuple[int, int]:
    for index, line in enumerate(lines):
        if line.strip() == SOUL_HEADING:
            end = len(lines)
            for later in range(index + 1, len(lines)):
                if lines[later].startswith("## "):
                    end = later
                    break
            return index, end
    return -1, -1


def merge_lines_into_soul(soul_path: str | Path, candidate_lines: list[str], *,
                          home: str | Path | None = None) -> dict[str, Any]:
    """Append candidate lines under the growth section; refuses past the entry cap."""
    from agent.growth_memory import _atomic_write, _backup

    path = Path(soul_path)
    if not path.exists():
        return {"success": False, "error": "没有 SOUL.md，无法合并。"}
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start, end = _section_bounds(lines)
    existing = [line for line in lines[start + 1:end] if line.strip().startswith("- ")] if start >= 0 else []
    wanted = [line for line in candidate_lines if line.strip() and line not in existing]
    if start >= 0 and len(existing) + len(wanted) > SOUL_MAX_ENTRIES:
        logger.info("[soul-cap] refuse existing=%d wanted=%d max=%d",
                    len(existing), len(wanted), SOUL_MAX_ENTRIES)
        return {"success": False, "error": "成长条目已满，等代谢提炼。",
                "reason": "soul_full"}
    if start < 0:
        lines.extend(["", SOUL_HEADING, ""])
        start = len(lines) - 2
        end = len(lines)
    insert = start + 1
    while insert < len(lines) and not lines[insert].strip():
        insert += 1
    for line in reversed(wanted):
        lines.insert(insert, line)
    _backup(Path(home) if home is not None else path.parent, path)
    _atomic_write(path, "\n".join(lines).rstrip() + "\n")
    return {"success": True, "merged": len(wanted)}


def _exam_could_not_run(run: dict[str, Any]) -> bool:
    """Every attempt died before scoring (timeout, missing model): not a candidate's fault."""
    attempts = [attempt for row in run.get("results") or [] for attempt in row.get("attempts") or []]
    return bool(attempts) and all(
        attempt.get("error") and not attempt.get("checks") for attempt in attempts)


def _row(run: dict[str, Any], case_id: str) -> dict[str, Any]:
    return next((row for row in run.get("results") or [] if row.get("id") == case_id), {})


def _read_candidates(paths: list[Path]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        rows.append({"path": str(path), "text": text})
    return rows


def _remove_candidates(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink()
        except OSError:
            logger.debug("candidate removal failed: %s", path, exc_info=True)


def _daily_state_path(home: Path) -> Path:
    return home / "exam" / DAILY_STATE_NAME


def _write_state(home: Path, payload: dict[str, Any]) -> None:
    path = _daily_state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _annotate_run(run_path: str | Path, **extra: Any) -> None:
    path = Path(run_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    data.update(extra)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _candidate_text(path: Path, row: dict[str, str]) -> str:
    lines = _candidate_lines(path)
    return "\n".join(lines) if lines else row.get("text", "")


def _filter_candidates(base: Path, stamp: str, rows: list[dict[str, str]],
                       paths: list[Path]) -> tuple[list[Path], list[dict[str, Any]]]:
    """Drop duplicates and upper-layer conflicts before spending an exam."""
    kept: list[Path] = []
    dropped: list[dict[str, Any]] = []
    for path, row in zip(paths, rows):
        text = _candidate_text(path, row)
        duplicate = soul_gate.duplicate_entry(text, home=base)
        if duplicate:
            dropped.append({"path": str(path), "text": text, "decision": "duplicate",
                            "reason": "重复", "detail": duplicate})
            _remove_candidates([path])
            continue
        check = soul_gate.precheck_candidate(text, home=base)
        if check.get("decision") == "conflict":
            dropped.append({"path": str(path), "text": text, "decision": "conflict",
                            "reason": "与上层冲突", "detail": check.get("raw", ""),
                            "error": check.get("error", "")})
            _remove_candidates([path])
            continue
        kept.append(path)
    if dropped:
        logger.info("[exam-gate] dropped=%d kept=%d decisions=%s", len(dropped), len(kept),
                    ",".join(str(item.get("decision", "")) for item in dropped))
        soul_gate.record_decisions(base, stamp, dropped)
    return kept, dropped


def _preview_line(line: str) -> str:
    return re.sub(r"^-\s*\[\d{4}-\d{2}-\d{2}\]\s*", "", (line or "").strip()).strip()


def run_daily_soul_exam(home: str | Path | None = None, *, repeats: int = 3,
                        timeout: float = 600.0, stamp: str | None = None,
                        baseline_rounds: int = soul_gate.BASELINE_ROUNDS,
                        baseline_repeats: int = soul_gate.BASELINE_REPEATS,
                        recheck_repeats: int = soul_gate.RECHECK_REPEATS
                        ) -> Optional[dict[str, Any]]:
    """One daily slow-channel SOUL merge; ``None`` when there is nothing to do or today's ran.

    The legacy examiner kwargs are kept for call-site compatibility and ignored.
    """
    del repeats, timeout, baseline_rounds, baseline_repeats, recheck_repeats
    base = _home(home)
    stamp = stamp or date.today().isoformat()
    state_path = _daily_state_path(base)
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if state.get("date") == stamp:
        return None
    candidates = pending_candidates(base)
    if not candidates:
        return None
    # Two reviews may land at once: only the first creates today's lock and runs the pass.
    lock_path = base / "exam" / f"daily-{stamp}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except FileExistsError:
        return None
    except OSError:
        logger.debug("daily soul merge lock unavailable; proceeding", exc_info=True)
    _write_state(base, {"date": stamp, "status": "running"})
    candidate_rows = _read_candidates(candidates)
    kept, dropped = _filter_candidates(base, stamp, candidate_rows, candidates)
    if not kept:
        reasons = list(dict.fromkeys(item["reason"] for item in dropped)) or ["没有可用候选"]
        reason = "、".join(reasons)
        line = f"未通过（{reason}）"
        _write_state(base, {"date": stamp, "status": "dropped", "line": line,
                            "decisions": [item["decision"] for item in dropped]})
        return {"line": line, "passed": False, "merged": False, "regressions": [],
                "reason": reason, "run_path": "", "dropped": dropped, "merged_lines": []}
    lines: list[str] = []
    for path in kept:
        lines.extend(_candidate_lines(path))

    try:
        merged_result = merge_lines_into_soul(base / "SOUL.md", lines, home=base)
        if not merged_result.get("success"):
            decision, merged = "discarded", False
            reason = str(merged_result.get("error") or "合并失败")
            _remove_candidates(kept)
            line = f"未通过（{reason}）"
            merged_lines: list[str] = []
        else:
            decision, merged = "merged", True
            reason = ""
            _remove_candidates(kept)
            previews = [_preview_line(ln) for ln in lines if _preview_line(ln)]
            summary = "；".join(previews)[:180]
            line = f"已更新 SOUL.md：{summary}" if summary else "已更新 SOUL.md"
            merged_lines = list(lines)
            logger.info("[soul-merge] home=%s merged=%d summary=%s", base, len(lines), summary)
        _write_state(base, {"date": stamp, "status": decision,
                            "line": line, "merged_lines": merged_lines})
        return {"line": line, "passed": merged, "merged": merged,
                "regressions": [], "reason": reason,
                "run_path": "", "dropped": dropped, "merged_lines": merged_lines}
    except Exception as exc:  # never take down the review thread
        logger.warning("daily soul merge failed: %s", exc, exc_info=True)
        _write_state(base, {"date": stamp, "status": "error", "error": str(exc)})
        return {"line": f"未通过（合并失败：{type(exc).__name__}）", "passed": False,
                "merged": False, "regressions": [], "reason": str(exc), "run_path": "",
                "dropped": dropped, "merged_lines": []}


def _baseline_summary(baseline: dict[str, Any]) -> dict[str, Any]:
    """Compact baseline facts for the run JSON (the rates, not six transcripts)."""
    return {"measured_at": baseline.get("measured_at"),
            "rounds": baseline.get("rounds"), "repeats": baseline.get("repeats"),
            "fingerprint": baseline.get("fingerprint"),
            "cases": baseline.get("cases"), "runs": baseline.get("runs")}


__all__ = [
    "CANDIDATES_DIRNAME", "candidate_path", "candidates_dir",
    "merge_lines_into_soul", "pending_candidates", "run_daily_soul_exam", "write_candidate",
]
