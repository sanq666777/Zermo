"""``hermes exam run``: run the behavioral examiner against a profile."""

from __future__ import annotations

import argparse
from typing import Any

from agent.examiner import ATTEMPT_TIMEOUT_SECONDS, ExamError, run_exam


def build_exam_parser(subparsers: Any) -> argparse.ArgumentParser:
    exam = subparsers.add_parser(
        "exam", help="Run the behavioral examiner (should / should_not / memory cases)")
    sub = exam.add_subparsers(dest="exam_command", metavar="<command>")
    run = sub.add_parser("run", help="Run every case three times and write a run JSON")
    run.add_argument("--profile", default="default",
                     help="Bot profile to examine (default: default)")
    run.add_argument("--only", default="", help="Run one case id")
    run.add_argument("--repeats", type=int, default=3,
                     help="Attempts per case; all must pass (default: 3)")
    run.add_argument("--timeout", type=float, default=ATTEMPT_TIMEOUT_SECONDS,
                     help="Seconds per attempt (default: 240)")
    run.add_argument("--keep", action="store_true",
                     help="Keep each attempt's temporary home for inspection")
    run.set_defaults(func=cmd_exam)
    return exam


def cmd_exam(args: argparse.Namespace) -> int:
    command = getattr(args, "exam_command", None)
    if command not in (None, "run"):
        print(f"unknown exam subcommand: {command}")
        return 2
    try:
        payload = run_exam(
            profile=getattr(args, "profile", "default") or "default",
            only=getattr(args, "only", "") or None,
            repeats=getattr(args, "repeats", 3),
            timeout=getattr(args, "timeout", ATTEMPT_TIMEOUT_SECONDS),
            keep=bool(getattr(args, "keep", False)),
        )
    except ExamError as exc:
        print(f"考官无法开始：{exc}")
        return 2
    for row in payload.get("results", []):
        mark = "通过" if row.get("passed") else "未过"
        print(f"[{mark}] {row['id']} ({row['kind']})")
        if row.get("passed"):
            continue
        for index, attempt in enumerate(row.get("attempts") or [], 1):
            if attempt.get("passed"):
                continue
            failed = [item for item in attempt.get("checks") or [] if not item.get("passed")]
            details = "; ".join(f"{item['check']}: {item.get('detail', '')}" for item in failed)
            reason = attempt.get("error") or details or attempt.get("judge", {}).get("verdict", "")
            print(f"  第 {index} 次：{reason}")
    summary = payload.get("summary", {})
    print(f"共 {summary.get('total', 0)} 题：通过 {summary.get('passed', 0)}，"
          f"未过 {summary.get('failed', 0)}")
    if payload.get("run_path"):
        print(f"结果：{payload['run_path']}")
    return 0 if not summary.get("failed") else 1


__all__ = ["build_exam_parser", "cmd_exam"]
