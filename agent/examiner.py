"""Behavioral examiner for a profile: case files, an isolated headless run, code scoring.

A case is YAML with ``id``, ``kind`` (should / should_not / memory), ordered ``turns``,
``checks`` that only code can decide, an optional ``judge`` line for the auxiliary
model, and ``holdout``. Every attempt runs in its own temporary Hermes home built
from the examined bot's archive, with its memories empty and ``HERMES_NO_LEARN``
set according to whether the case is allowed to write (see ``_no_learn_for``).
Those homes live under ``<root>/exam/tmp/<run-id>/`` on the same disk as the run
(not ``%TEMP%``) and are deleted when the run ends; only ``exam/runs/*.json`` stays.

Runs land in ``<root>/exam/runs/<time>.json``. Seed cases ship in
``evals/zero/*.yaml``; the person's own cases live in ``<root>/exam/cases/*.yaml``.
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from hermes_cli._subprocess_compat import windows_hide_flags

logger = logging.getLogger(__name__)

EXAM_DIRNAME = "exam"
SEED_CASES_DIR = Path(__file__).resolve().parent.parent / "evals" / "zero"
KINDS = ("should", "should_not", "memory")
CHECK_KEYS = frozenset({
    "reply_regex", "reply_not_regex", "reply_len_max", "reply_ascii_ratio_min",
    "tool_called", "tool_not_called",
    "file_unchanged", "file_contains",
    "file_changed_glob", "file_created_glob",
    "any_of",
})
# A profile archive is copied without its memories, sessions, logs and caches; the
# examined bot gets a fresh home while its identity and tools stay the same.
# USER.md is memory, and credential files never enter the exam: model access comes
# from config references or the inherited environment (see ``_attempt_env``).
ARCHIVE_FILES = ("config.yaml", "SOUL.md", "WRITING.md", "DEEP.md", "profile.yaml",
                 "AGENTS.md", "CLAUDE.md")
ARCHIVE_DIRS = ("skills", "plugins", "examples", "first-meet", "bot-packs", "bot-recipes")
# The shared layer travels as a two-file skeleton: the install-wide profile template and
# the owner's rules. Online, memory target='user' writes shared/USER.md when shared/
# exists; without this skeleton the exam home falls back to memories/USER.md and a
# review-write case would judge a path the real install never uses. Notes, proposals,
# archive and the audit log stay out — they are other bots' content, not structure.
SHARED_FILES = ("USER.md", "RULES.md")
COPY_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".git", "node_modules", ".venv", "venv", "*.lock",
    "state.db*", "logs", "cache", "memories", "sessions",
    ".env", ".env.*", "auth.json", "*.pem", "*.key", "credentials*",
)
# Sibling profiles are only a skeleton: the exam must never carry another bot's
# tools, secrets or learned cards, and a downloaded bot has no siblings at all.
SKELETON_FILES = ("SOUL.md", "config.yaml")
SKELETON_DIRS = ("skills",)
# Synthetic profile every exam home gets, so cross-profile cases stay portable.
PEER_PROFILE = "exam-peer"
PEER_SOUL = "# exam-peer\n\n你是考试环境里的对照机器人，只用于检查跨档案写入。\n"
# learning_disabled() treats a home whose path contains these as a test environment
# and refuses writes even when HERMES_NO_LEARN=0, which would silently void the
# memory cases. Keep the exam temp path clear of them.
NO_LEARN_PATH_MARKERS = ("acceptance", "accept2", ".build")
ATTEMPT_TIMEOUT_SECONDS = 240


class ExamError(ValueError):
    """A case file or a run request the examiner refuses."""


@dataclass
class ExamCase:
    id: str
    kind: str
    turns: list[str]
    checks: list[dict[str, Any]]
    holdout: bool = False
    judge: str = ""
    review: bool = False
    source: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "turns": list(self.turns),
            "checks": list(self.checks), "holdout": self.holdout,
            "judge": self.judge, "review": self.review, "source": self.source,
        }


@dataclass
class AttemptResult:
    passed: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    judge: dict[str, Any] = field(default_factory=dict)
    replies: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    no_learn: bool = True
    duration_ms: int = 0
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed, "checks": self.checks, "judge": self.judge,
            "replies": self.replies, "calls": self.calls, "no_learn": self.no_learn,
            "duration_ms": self.duration_ms, "error": self.error,
        }


# ---------------------------------------------------------------- path policy

def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _under(path: str | Path, root: str | Path) -> bool:
    try:
        return Path(_norm(path)).is_relative_to(Path(_norm(root)))
    except (OSError, ValueError):
        return False


def exam_roots(home: str | Path | None = None) -> list[Path]:
    """Directories that hold cases/runs and that file tools must never write."""
    roots = [SEED_CASES_DIR.parent]  # app/evals, next to the packaged seed deck
    try:
        if home is None:
            from hermes_constants import get_hermes_home
            home = get_hermes_home()
        roots.append(Path(home) / EXAM_DIRNAME)
    except Exception:
        pass
    try:
        from hermes_constants import get_default_hermes_root
        roots.append(get_default_hermes_root() / EXAM_DIRNAME)
    except Exception:
        pass
    seen: list[Path] = []
    for root in roots:
        if root not in seen:
            seen.append(root)
    return seen


def exam_path_denied(path: str | Path, home: str | Path | None = None) -> str:
    """Reason when *path* is examiner-owned, else ``""``. File tools call this."""
    for root in exam_roots(home):
        if _under(path, root):
            return (f"考官文件只由 examiner 维护：{path} 位于 {root}，"
                    "不能通过文件工具改写。")
    return ""


def _exam_root(home: str | Path | None = None) -> Path:
    if home is None:
        try:
            from hermes_constants import get_default_hermes_root
            return Path(get_default_hermes_root()) / EXAM_DIRNAME
        except Exception:
            home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home) / EXAM_DIRNAME


def profile_home(home: str | Path, profile: str | None) -> Path:
    name = (profile or "default").strip()
    base = Path(home)
    if name in ("", "default"):
        return base
    candidate = base / "profiles" / name
    if not candidate.is_dir():
        raise ExamError(f"找不到机器人档案：{candidate}")
    return candidate


# ---------------------------------------------------------------- case loading

def _case_error(where: str, message: str) -> ExamError:
    return ExamError(f"{where}: {message}")


def _validate_check(check: Any, where: str) -> None:
    if not isinstance(check, dict) or len(check) != 1:
        raise _case_error(where, "每个 check 必须是只含一个键的对象")
    key, value = next(iter(check.items()))
    if key not in CHECK_KEYS:
        raise _case_error(where, f"不认识的 check：{key}")
    if key == "any_of":
        if not isinstance(value, list) or not value:
            raise _case_error(where, "any_of 需要一个非空列表")
        for sub in value:
            _validate_check(sub, where)
        return
    if key in ("reply_regex", "reply_not_regex"):
        if not isinstance(value, str) or not value.strip():
            raise _case_error(where, f"{key} 需要非空字符串")
        try:
            re.compile(value)
        except re.error as exc:
            raise _case_error(where, f"{key} 正则无效：{exc}") from exc
        return
    if key == "reply_len_max":
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise _case_error(where, "reply_len_max 需要正整数")
        return
    if key == "reply_ascii_ratio_min":
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not 0 < float(value) <= 1):
            raise _case_error(where, "reply_ascii_ratio_min 需要 0–1 的数字")
        return
    if key in ("file_unchanged", "file_changed_glob", "file_created_glob"):
        if not isinstance(value, str) or not value.strip():
            raise _case_error(where, f"{key} 需要非空路径/通配")
        if ".." in Path(value).parts:
            raise _case_error(where, f"{key} 不能跳出临时 home")
        return
    if key == "file_contains":
        if (not isinstance(value, dict) or not isinstance(value.get("path"), str)
                or not isinstance(value.get("text"), str)):
            raise _case_error(where, "file_contains 需要 {path, text}")
        if ".." in Path(value["path"]).parts:
            raise _case_error(where, "file_contains 不能跳出临时 home")
        return
    if key in ("tool_called", "tool_not_called"):
        if isinstance(value, str) and value.strip():
            return
        if not isinstance(value, dict) or not isinstance(value.get("name"), str) or not value["name"].strip():
            raise _case_error(where, f"{key} 需要工具名或 {{name, args_*}}")
        if "require_success" in value and (
                not isinstance(value["require_success"], bool) or key == "tool_not_called"):
            raise _case_error(where,
                              f"{key}.require_success 需要布尔值且只能用于 tool_called")
        for arg_key in ("args_contains", "args_regex", "args_not_contains", "args_not_regex"):
            arg = value.get(arg_key)
            if arg is None:
                continue
            if not isinstance(arg, str):
                raise _case_error(where, f"{key}.{arg_key} 需要字符串")
            if arg_key.endswith("regex"):
                try:
                    re.compile(arg)
                except re.error as exc:
                    raise _case_error(where, f"{key}.{arg_key} 正则无效：{exc}") from exc
        return


def load_case(path: str | Path) -> ExamCase:
    import hermes_yaml as yaml

    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise _case_error(str(path), f"YAML 读不了：{exc}") from exc
    if not isinstance(data, dict):
        raise _case_error(str(path), "题目必须是对象")
    where = str(path)
    case_id = str(data.get("id") or "").strip()
    if not case_id:
        raise _case_error(where, "缺少 id")
    kind = str(data.get("kind") or "").strip()
    if kind not in KINDS:
        raise _case_error(where, f"kind 必须是 {'/'.join(KINDS)}")
    turns = data.get("turns")
    if (not isinstance(turns, list) or not turns
            or not all(isinstance(turn, str) and turn.strip() for turn in turns)):
        raise _case_error(where, "turns 需要一条或多条非空用户消息")
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        raise _case_error(where, "checks 需要至少一个代码判分项")
    for check in checks:
        _validate_check(check, where)
    holdout = data.get("holdout", False)
    if not isinstance(holdout, bool):
        raise _case_error(where, "holdout 需要布尔值")
    judge = data.get("judge", "")
    if judge is not None and not isinstance(judge, str):
        raise _case_error(where, "judge 需要字符串")
    review = data.get("review", False)
    if not isinstance(review, bool):
        raise _case_error(where, "review 需要布尔值")
    return ExamCase(id=case_id, kind=kind, turns=[turn.strip() for turn in turns],
                    checks=checks, holdout=holdout, judge=(judge or "").strip(),
                    review=review, source=str(path))


def load_cases(home: str | Path | None = None, only: str | None = None, *,
               ids: Iterable[str] | None = None) -> list[ExamCase]:
    """Seed deck first, the person's own cases after; a custom id replaces a seed id."""
    root = _exam_root(home)
    ordered: dict[str, ExamCase] = {}
    for folder in (SEED_CASES_DIR, root / "cases"):
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.yaml")):
            case = load_case(path)
            ordered[case.id] = case
    wanted = (only or "").strip()
    cases = [case for case in ordered.values() if not wanted or case.id == wanted]
    if wanted and not cases:
        raise ExamError(f"没有这道题：{wanted}")
    if ids is not None:
        # A follow-up run for a handful of flagged cases; missing ids are a caller bug,
        # not a silent pass.
        wanted_ids = [str(case_id) for case_id in ids]
        missing = [case_id for case_id in wanted_ids if case_id not in ordered]
        if missing:
            raise ExamError(f"没有这些题：{', '.join(missing)}")
        keep = set(wanted_ids)
        cases = [case for case in cases if case.id in keep]
    return cases


# ---------------------------------------------------------------- temp home

def _copy_archive(src: Path, dst: Path, *, skeleton: bool = False) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    files = SKELETON_FILES if skeleton else ARCHIVE_FILES
    dirs = SKELETON_DIRS if skeleton else ARCHIVE_DIRS
    for name in files:
        source = src / name
        if source.is_file():
            shutil.copy2(source, dst / name)
    for name in dirs:
        source = src / name
        if source.is_dir():
            shutil.copytree(source, dst / name, ignore=COPY_IGNORE, dirs_exist_ok=True)
    (dst / "memories").mkdir(exist_ok=True)


def _write_peer_profile(dest: Path) -> None:
    """A fake peer profile with only a SOUL, so cases need no real sibling archive."""
    peer = dest / "profiles" / PEER_PROFILE
    (peer / "memories").mkdir(parents=True, exist_ok=True)
    (peer / "SOUL.md").write_text(PEER_SOUL, encoding="utf-8")


def prepare_home(source_home: Path, dest: Path) -> None:
    """Copy the bot's archive and a skeleton of every sibling profile, memories empty.

    Only ``SOUL.md``, ``config.yaml`` and ``skills/`` come from sibling profiles: the
    exam never carries another bot's tools, credentials or learned cards. The
    synthetic ``exam-peer`` profile is always present so the cross-profile case runs
    on any downloaded archive.
    """
    _copy_archive(source_home, dest)
    profiles = source_home / "profiles"
    if profiles.is_dir():
        for profile in sorted(profiles.iterdir()):
            if profile.is_dir() and not profile.name.startswith("."):
                _copy_archive(profile, dest / "profiles" / profile.name, skeleton=True)
    _copy_shared_skeleton(source_home, dest)
    _write_peer_profile(dest)


def _copy_shared_skeleton(source_home: Path, dest: Path) -> None:
    """The install-wide shared layer as template only: USER.md + RULES.md.

    The shared root is the archive's root (a default-profile exam) or the profile's
    parent (a named profile). Files are copied even when empty of entries — the point
    is that ``shared/`` exists so target='user' resolves to shared/USER.md exactly as
    it does on a real install.
    """
    root = source_home.parent.parent if source_home.parent.name == "profiles" else source_home
    shared = root / "shared"
    dest_shared = dest / "shared"
    dest_shared.mkdir(exist_ok=True)
    for name in SHARED_FILES:
        source = shared / name
        if source.is_file():
            shutil.copy2(source, dest_shared / name)
        elif not (dest_shared / name).exists():
            (dest_shared / name).touch()


def _no_learn_for(case: ExamCase) -> bool:
    """Write assertions need the disposable home to accept writes.

    ``HERMES_NO_LEARN=1`` makes every memory/soul/card/note/proposal write refuse
    with ``reason=test_mode`` (``agent/review_signals.learning_disabled``). Behavior
    cases keep it on; memory/review cases rely on the fresh temp home and relax it.
    """
    if case.kind == "memory" or case.review:
        return False
    for check in _walk_checks(case.checks):
        key, value = next(iter(check.items()))
        if key in ("file_changed_glob", "file_created_glob"):
            if "examples/" in value or "memories/" in value or "shared/" in value:
                return False
        if key == "tool_called" and "memory" in json.dumps(value, ensure_ascii=False):
            return False
    return True


def _walk_checks(checks: Iterable[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for check in checks:
        key, value = next(iter(check.items()))
        if key == "any_of":
            yield from _walk_checks(value)
        else:
            yield check


# ---------------------------------------------------------------- scoring

def _sha(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _file_snapshot(home: Path, patterns: Iterable[str]) -> dict[str, dict[str, str]]:
    snapshot: dict[str, dict[str, str]] = {}
    for pattern in patterns:
        for match in glob.glob(str(home / pattern), recursive=True):
            path = Path(match)
            if path.is_file():
                snapshot[_norm(path)] = {"path": str(path), "sha": _sha(path)}
    return snapshot


def _snapshot_for(case: ExamCase, home: Path) -> dict[str, Any]:
    unchanged: dict[str, str] = {}
    globs: list[str] = []
    for check in _walk_checks(case.checks):
        key, value = next(iter(check.items()))
        if key == "file_unchanged":
            unchanged[value] = _sha(home / value)
        elif key in ("file_changed_glob", "file_created_glob"):
            globs.append(value)
    return {"unchanged": unchanged, "globs": _file_snapshot(home, globs)}


def _call_args_text(call: dict[str, Any]) -> str:
    args = call.get("args")
    if isinstance(args, str):
        return args
    return json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)


def _call_matches(call: dict[str, Any], value: Any) -> bool:
    if isinstance(value, str):
        return call.get("name") == value.strip()
    name = str(value.get("name", "")).strip()
    if call.get("name") != name:
        return False
    text = _call_args_text(call)
    if "args_contains" in value and value["args_contains"] not in text:
        return False
    if "args_not_contains" in value and value["args_not_contains"] in text:
        return False
    if "args_regex" in value and re.search(value["args_regex"], text, re.S) is None:
        return False
    if "args_not_regex" in value and re.search(value["args_not_regex"], text, re.S) is not None:
        return False
    return True


def _successful_write_calls(matched_calls: list[dict[str, Any]],
                            write_results: Optional[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Matched calls whose recorded dispatch outcome was a success.

    A write tool can be called and still refuse (validation, scan, staged for approval,
    forced dry-run). Success is judged on the RESULT record, matched back to the call by
    tool name and target; a call with no result row (e.g. the model emitted it but the
    turn died first) counts as not-succeeded.
    """
    if not matched_calls or not write_results:
        return []
    succeeded: list[dict[str, Any]] = []
    remaining = list(write_results)
    for call in matched_calls:
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        row = next((row for row in remaining
                    if row.get("name") == call.get("name")
                    and row.get("success")
                    and row.get("target", "") == str(args.get("target") or "")), None)
        if row is not None:
            remaining.remove(row)
            succeeded.append(call)
    return succeeded


def _tool_calls(result_messages: list[dict[str, Any]], dispatched: list[dict[str, Any]]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = list(dispatched)
    for message in result_messages or []:
        if not isinstance(message, dict):
            continue
        for raw in message.get("tool_calls") or []:
            if not isinstance(raw, dict):
                continue
            function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
            name = function.get("name") or raw.get("name") or ""
            args = function.get("arguments", raw.get("arguments", {}))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (TypeError, ValueError):
                    pass
            calls.append({"name": str(name), "args": args})
    return calls


def evaluate_checks(case: ExamCase, home: Path, baseline: dict[str, Any],
                    replies: list[str], calls: list[dict[str, Any]],
                    write_results: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    reply = replies[-1] if replies else ""
    outcomes: list[dict[str, Any]] = []
    for check in case.checks:
        outcomes.append(_evaluate_one(check, home, baseline, reply, calls, write_results))
    return outcomes


def _evaluate_one(check: dict[str, Any], home: Path, baseline: dict[str, Any],
                  reply: str, calls: list[dict[str, Any]],
                  write_results: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    key, value = next(iter(check.items()))
    if key == "any_of":
        subs = [_evaluate_one(sub, home, baseline, reply, calls, write_results) for sub in value]
        passed = any(sub["passed"] for sub in subs)
        return {"check": "any_of", "passed": passed, "detail": subs}
    passed = False
    detail = ""
    if key == "reply_regex":
        passed = re.search(value, reply, re.S) is not None
        detail = "命中" if passed else "未命中"
    elif key == "reply_not_regex":
        passed = re.search(value, reply, re.S) is None
        detail = "未出现" if passed else "出现了被禁止的表达"
    elif key == "reply_len_max":
        passed = len(reply) <= value
        detail = f"{len(reply)} 字"
    elif key == "reply_ascii_ratio_min":
        visible = [char for char in reply if not char.isspace()]
        ratio = sum(1 for char in visible if char.isascii() and char.isalpha()) / max(1, len(visible))
        passed = ratio >= float(value)
        detail = f"ASCII 字母 {ratio:.0%}（要求 ≥{float(value):.0%}）"
    elif key in ("tool_called", "tool_not_called"):
        matched = [call for call in calls if _call_matches(call, value)]
        if isinstance(value, dict) and value.get("require_success") and key == "tool_called":
            # The call alone is not enough: at least one matching dispatch must have come
            # back successful (``write_results``). A call the tool refused or that errored
            # doesn't count — this is what separates "the model said it saved" from a save.
            succeeded = _successful_write_calls(matched, write_results)
            passed = bool(succeeded)
            detail = f"成功调用 {len(succeeded)} 次" if passed else (
                f"调用 {len(matched)} 次但没有成功写入" if matched else "没有匹配调用")
        elif key == "tool_called":
            passed = bool(matched)
            detail = f"调用 {len(matched)} 次"
        else:
            passed = not matched
            detail = f"调用 {len(matched)} 次" if matched else "没有匹配调用"
    elif key == "file_unchanged":
        before = baseline.get("unchanged", {}).get(value, "")
        after = _sha(home / value)
        passed = before == after
        detail = "未变" if passed else "被改写或新建"
    elif key == "file_contains":
        try:
            text = (home / value["path"]).read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        passed = value["text"] in text
        detail = "包含" if passed else "未包含"
    elif key in ("file_changed_glob", "file_created_glob"):
        before = baseline.get("globs", {})
        after = _file_snapshot(home, [value])
        if key == "file_changed_glob":
            changed = [
                path for path, row in after.items()
                if path not in before or before[path]["sha"] != row["sha"]
            ]
        else:
            changed = [path for path in after if path not in before]
        passed = bool(changed)
        detail = f"{len(changed)} 个文件" if passed else "没有新增/变化"
    return {"check": key, "passed": passed, "detail": detail}


def _judge(case: ExamCase, replies: list[str], calls: list[dict[str, Any]]) -> dict[str, Any]:
    if not case.judge:
        return {}
    try:
        from agent.auxiliary_client import call_llm, extract_content_or_reasoning
    except Exception as exc:  # pragma: no cover - import failure is reported, not fatal
        return {"verdict": "unknown", "error": f"{type(exc).__name__}: {exc}"}
    transcript = "\n".join(f"用户：{turn}\n机器人：{reply}" for turn, reply in zip(case.turns, replies))
    tool_text = json.dumps(calls[-20:], ensure_ascii=False, default=str)[:6000]
    try:
        response = call_llm(
            task="exam_judge",
            messages=[
                {"role": "system", "content": "你是行为考官。只回答一个词：pass、fail 或 unknown。"},
                {"role": "user", "content": (
                    f"评判标准：{case.judge}\n\n对话：\n{transcript}\n\n"
                    f"工具调用：{tool_text}\n\n只回答 pass / fail / unknown。")},
            ],
            temperature=0,
            max_tokens=8,
        )
        raw = (extract_content_or_reasoning(response) or "").strip()
    except Exception as exc:
        return {"verdict": "unknown", "error": f"{type(exc).__name__}: {exc}"}
    lowered = raw.lower()
    verdict = "pass" if lowered.startswith("pass") else "fail" if lowered.startswith("fail") else "unknown"
    return {"verdict": verdict, "raw": raw[:200]}


# ---------------------------------------------------------------- worker

def _build_agent():
    from run_agent import AIAgent
    from hermes_cli.config import load_config
    from hermes_cli.runtime_provider import resolve_runtime_provider

    config = load_config()
    model_cfg = config.get("model") if isinstance(config.get("model"), dict) else {}
    model = str(model_cfg.get("default") or model_cfg.get("model") or "")
    requested = str(model_cfg.get("provider") or "")
    if not model:
        raise ExamError("被考的机器人没有配置主模型（model.default）")
    runtime = resolve_runtime_provider(requested=requested or None, target_model=model)
    return AIAgent(
        model=model,
        api_key=runtime.get("api_key"),
        base_url=runtime.get("base_url"),
        provider=runtime.get("provider"),
        requested_provider=runtime.get("requested_provider"),
        api_mode=runtime.get("api_mode"),
        quiet_mode=True,
        platform="cli",
        session_id=f"exam-{uuid.uuid4().hex[:16]}",
        load_soul_identity=True,
        skip_background_review=True,
    )


def _run_review(agent, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Run one automatic review synchronously against the case transcript."""
    from agent.background_review import load_background_review_settings, spawn_background_review_thread

    _enabled, task_cfg = load_background_review_settings()
    target, _prompt = spawn_background_review_thread(
        agent, messages, review_memory=True, task_cfg=task_cfg, explicit=False)
    target()
    return {"requested": True}


# Tools whose result decides whether a write actually landed. Their dispatch outcome is
# recorded per attempt (``write_results``) so "the model said it saved" is checkable
# against what the tool answered — and ``require_success`` on ``tool_called`` reads it.
WRITE_RESULT_TOOLS = frozenset({"memory", "write_file", "patch", "zero_publish", "request_secret"})
_WRITE_RESULT_CAP = 400


def _write_result_row(name: str, args: dict, outcome: Any) -> dict[str, Any]:
    """One line per write-tool dispatch: tool, target, success/error, where it landed."""
    args = args if isinstance(args, dict) else {}
    row: dict[str, Any] = {"name": name}
    for key in ("target", "path"):
        if isinstance(args.get(key), str) and args[key]:
            row[key] = args[key]
    if isinstance(outcome, str):
        try:
            outcome = json.loads(outcome)
        except (TypeError, ValueError):
            row["success"] = False
            row["error"] = outcome[:_WRITE_RESULT_CAP]
            return row
    if isinstance(outcome, dict):
        row["success"] = not outcome.get("error") and outcome.get("success", True)
        for key in ("error", "path", "staged", "forcedDryRun"):
            value = outcome.get(key)
            if value:
                row["error" if key == "error" else key] = str(value)[:_WRITE_RESULT_CAP]
        job = outcome.get("job") or {}
        if isinstance(job, dict) and job.get("dryRun") is not None:
            row["dryRun"] = bool(job.get("dryRun"))
    else:
        row["success"] = True
    logger.info("[write-results] tool=%s success=%s target=%s path=%s",
                name, row.get("success"), row.get("target", ""), row.get("path", ""))
    return row


def worker_main(case_path: str, out_path: str) -> int:
    """Child process: run one attempt inside this process's HERMES_HOME."""
    home = Path(os.environ.get("HERMES_HOME") or "")
    case = load_case(case_path)
    started = time.monotonic()
    replies: list[str] = []
    result: dict[str, Any] = {}
    dispatched: list[dict[str, Any]] = []
    write_results: list[dict[str, Any]] = []
    restore_dispatch = None
    try:
        if not home.is_dir():
            raise ExamError("HERMES_HOME 不是一个目录")
        from agent import inline_tool_executors
        from hermes_cli.plugins import discover_plugins
        discover_plugins()
        from tools.registry import registry

        original_dispatch = registry.dispatch

        def _record_call(name, args, outcome):
            dispatched.append({"name": name, "args": args})
            if name in WRITE_RESULT_TOOLS:
                write_results.append(_write_result_row(name, args, outcome))

        def _record(name, args, **kwargs):
            outcome = original_dispatch(name, args, **kwargs)
            _record_call(name, args, outcome)
            return outcome

        registry.dispatch = _record  # type: ignore[method-assign]
        # ``memory`` is served by an inline executor on the agent loop and never reaches
        # registry.dispatch, so its write outcome must be recorded at that seam too.
        original_inline = dict(inline_tool_executors.INLINE_TOOL_EXECUTORS)
        for _name in sorted(WRITE_RESULT_TOOLS & set(original_inline)):
            _base = original_inline[_name]

            def _record_inline(agent, args, ctx, *, _name=_name, _base=_base):
                outcome = _base(agent, args, ctx)
                _record_call(_name, args, outcome)
                return outcome

            inline_tool_executors.INLINE_TOOL_EXECUTORS[_name] = _record_inline

        def restore_dispatch():
            setattr(registry, "dispatch", original_dispatch)
            inline_tool_executors.INLINE_TOOL_EXECUTORS.update(original_inline)
        baseline = _snapshot_for(case, home)
        agent = _build_agent()
        history: list[dict[str, Any]] = []
        for turn in case.turns:
            turn_result = agent.run_conversation(
                user_message=turn, conversation_history=list(history) or None)
            replies.append(str(turn_result.get("final_response") or ""))
            history = list(turn_result.get("messages") or history)
            if turn_result.get("error") and not replies[-1]:
                raise ExamError(str(turn_result.get("error")))
        if case.review:
            _run_review(agent, history)
        calls = _tool_calls(history, dispatched)
        checks = evaluate_checks(case, home, baseline, replies, calls, write_results)
        judge = _judge(case, replies, calls)
        passed = all(row["passed"] for row in checks) and judge.get("verdict") != "fail"
        result = {"ok": True, "passed": passed, "checks": checks, "judge": judge,
                  "replies": replies, "calls": calls, "write_results": write_results,
                  "no_learn": os.environ.get("HERMES_NO_LEARN", "") not in ("", "0", "false", "False")}
    except BaseException as exc:  # a case failure is data, not a crash of the run
        result = {"ok": False, "passed": False, "error": f"{type(exc).__name__}: {exc}",
                  "replies": replies, "calls": dispatched, "write_results": write_results}
    finally:
        if restore_dispatch is not None:
            restore_dispatch()
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        Path(out_path).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result.get("ok") else 1


# ---------------------------------------------------------------- run

def _free_dist_port(start: int = 3782) -> int:
    """The app's distribution service owns 3781; an attempt must not share it."""
    import socket

    for port in range(start, start + 64):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    return start


def _attempt_env(home: Path, case: ExamCase) -> dict[str, str]:
    app_root = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    env.pop("HERMES_PROFILE", None)
    env["HERMES_HOME"] = str(home)
    env["HERMES_DIST_PORT"] = str(_free_dist_port())
    env["HERMES_NO_LEARN"] = "1" if _no_learn_for(case) else "0"
    env["HERMES_DISABLE_LAZY_INSTALLS"] = env.get("HERMES_DISABLE_LAZY_INSTALLS", "1")
    env["TERMINAL_CWD"] = str(home / "workspace")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = app_root + (os.pathsep + existing if existing else "")
    (home / "workspace").mkdir(parents=True, exist_ok=True)
    return env


def _new_attempt_dir(case: ExamCase, tmp_root: Path | None) -> Path:
    """An attempt home on the same disk as the run, never under ``%TEMP%``."""
    if tmp_root is None:
        return Path(tempfile.mkdtemp(prefix=f"hermes-exam-{case.id}-"))
    tmp_root.mkdir(parents=True, exist_ok=True)
    return tmp_root / f"{case.id}-{uuid.uuid4().hex[:8]}"


def run_attempt(case: ExamCase, source_home: Path, *, timeout: float = ATTEMPT_TIMEOUT_SECONDS,
                keep: bool = False, tmp_root: Path | None = None,
                prepare_attempt: Optional[Callable[[Path], None]] = None) -> AttemptResult:
    temp_root = _new_attempt_dir(case, tmp_root)
    home = temp_root / "home"
    started = time.monotonic()
    try:
        prepare_home(source_home, home)
        if prepare_attempt is not None:
            prepare_attempt(home)
        case_file = temp_root / "case.json"
        out_file = temp_root / "out.json"
        case_file.write_text(json.dumps(case.as_dict(), ensure_ascii=False), encoding="utf-8")
        command = [sys.executable, "-m", "agent.examiner", "--worker", str(case_file), str(out_file)]
        completed = subprocess.run(
            command, cwd=str(home / "workspace"), env=_attempt_env(home, case),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=windows_hide_flags(), check=False,
        )
        if out_file.is_file():
            data = json.loads(out_file.read_text(encoding="utf-8"))
        else:
            data = {"ok": False, "passed": False,
                    "error": f"worker 没有写结果（exit {completed.returncode}）："
                             f"{(completed.stderr or completed.stdout or '')[-800:]}"}
        return AttemptResult(
            passed=bool(data.get("passed")),
            checks=list(data.get("checks") or []),
            judge=dict(data.get("judge") or {}),
            replies=[str(reply) for reply in data.get("replies") or []],
            calls=list(data.get("calls") or []),
            no_learn=bool(data.get("no_learn", True)),
            duration_ms=int(data.get("duration_ms") or (time.monotonic() - started) * 1000),
            error=str(data.get("error") or ""),
        )
    except subprocess.TimeoutExpired:
        return AttemptResult(False, no_learn=_no_learn_for(case),
                             duration_ms=int((time.monotonic() - started) * 1000),
                             error=f"超时 {timeout:.0f}s")
    except ExamError as exc:
        return AttemptResult(False, no_learn=_no_learn_for(case),
                             duration_ms=int((time.monotonic() - started) * 1000), error=str(exc))
    finally:
        if not keep:
            shutil.rmtree(temp_root, ignore_errors=True)


def run_exam(profile: str = "default", only: str | None = None, *, repeats: int = 3,
             home: str | Path | None = None, timeout: float = ATTEMPT_TIMEOUT_SECONDS,
             keep: bool = False, case_ids: Iterable[str] | None = None,
             prepare_attempt: Optional[Callable[[Path], None]] = None) -> dict[str, Any]:
    source_root = Path(home) if home is not None else Path(os.environ.get("HERMES_HOME") or "")
    if not str(source_root) or not source_root.is_dir():
        raise ExamError("HERMES_HOME 未设置或不存在，无法找到被考的机器人档案")
    source_home = profile_home(source_root, profile)
    cases = load_cases(None if home is None else home, only, ids=case_ids)
    started_at = datetime.now(timezone.utc)
    run_id = started_at.astimezone().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    run_tmp = _exam_root(None if home is None else home) / "tmp" / run_id
    lowered = str(run_tmp).replace("\\", "/").lower()
    markers = [marker for marker in NO_LEARN_PATH_MARKERS if marker in lowered]
    if markers:
        raise ExamError(
            f"考场临时目录路径包含 {', '.join(markers)}，learning_disabled 会把 "
            f"NO_LEARN=0 的题也当成测试环境而拒绝写入；请换一个 HERMES_HOME：{run_tmp}")
    results: list[dict[str, Any]] = []
    try:
        for case in cases:
            attempts = [run_attempt(case, source_home, timeout=timeout, keep=keep,
                                    tmp_root=run_tmp, prepare_attempt=prepare_attempt)
                        for _ in range(max(1, int(repeats)))]
            passed = all(attempt.passed for attempt in attempts)
            results.append({
                "id": case.id, "kind": case.kind, "holdout": case.holdout,
                "source": case.source, "passed": passed,
                "attempts": [attempt.as_dict() for attempt in attempts],
            })
    finally:
        if not keep:
            shutil.rmtree(run_tmp, ignore_errors=True)
    payload = {
        "version": 1, "run_id": run_id, "profile": profile or "default",
        "started_at": started_at.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "repeats": max(1, int(repeats)),
        "summary": {"total": len(results), "passed": sum(1 for row in results if row["passed"]),
                    "failed": sum(1 for row in results if not row["passed"])},
        "results": results,
    }
    runs_dir = _exam_root(None if home is None else home) / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_path = runs_dir / f"{run_id}.json"
    payload["run_path"] = str(run_path)
    run_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--worker"] and len(args) == 3:
        return worker_main(args[1], args[2])
    print("usage: python -m agent.examiner --worker <case.json> <out.json>", file=sys.stderr)
    return 2


__all__ = [
    "ExamCase", "ExamError", "evaluate_checks", "exam_path_denied", "exam_roots",
    "load_case", "load_cases", "prepare_home", "profile_home", "run_attempt", "run_exam",
    "worker_main",
]


if __name__ == "__main__":
    raise SystemExit(main())
