"""交付闸门：改过文件、准备收尾时，检查这一轮改完之后有没有跑过验证。

Official Hermes tracks the files a turn changed and calls ``pre_verify`` at the stop point with
``changed_paths``. This plugin watches ``post_tool_call`` in order to know whether a verification
command (tests / build / lint / running a script / dryRun) succeeded AFTER the last edit:

* edited and not verified since → one ``continue`` nudge asking to verify or say it is unverified;
* still not verified after that → let the turn finish, and ``transform_llm_output`` appends one
  line "未验证：…" to the reply, so it never rests on the model remembering to say so.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

_NUDGE_LIMIT = 1
_MUTATING_TOOLS = frozenset({"write_file", "patch", "edit_file", "apply_patch"})

_VERIFY_PATTERNS = (
    re.compile(r"\bpytest\b"), re.compile(r"\bpy\.test\b"), re.compile(r"\bunittest\b"), re.compile(r"\btox\b"),
    re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|build|lint|typecheck|check)\b"),
    re.compile(r"\bgo\s+(?:test|build|vet)\b"), re.compile(r"\bcargo\s+(?:test|build|check|clippy)\b"),
    re.compile(r"\b(?:tsc|mypy|pyright|ruff|eslint|flake8|pylint|black|prettier|vitest|jest|playwright|cypress)\b"),
    re.compile(r"\bmake\b"), re.compile(r"\bcmake\s+--build\b"), re.compile(r"\bgradlew?\b"), re.compile(r"\bmvn\b"),
    re.compile(r"\bdotnet\s+(?:test|build)\b"), re.compile(r"\bhermes\s+verify\b"), re.compile(r"dry[-_]?run"),
    re.compile(r"--check\b"),
    re.compile(r"\b(?:python|py|node|bash|sh|pwsh|powershell)\b[^\n]*\.(?:py|js|mjs|cjs|ts|sh|ps1|bat)\b"),
    re.compile(r"\b(?:python|py|node)\b\s+-[ce]\b"),
)
_NON_VERIFY_HEAD = re.compile(r"^\s*(?:ls|dir|cat|type|head|tail|less|more|grep|rg|find|git\s+(?:status|diff|log|show))\b")
_JSON_EXIT = re.compile(r'"exit_code"\s*:\s*(-?\d+)')
_JSON_SUCCESS = re.compile(r'"success"\s*:\s*(true|false)')


def is_verification_command(command: Any) -> bool:
    text = str(command or "").strip()
    if not text or _NON_VERIFY_HEAD.match(text):
        return False
    return any(pattern.search(text) for pattern in _VERIFY_PATTERNS)


def _result_ok(result: Any, status: str = "") -> bool:
    if status:
        return status.lower() in ("ok", "success", "succeeded")
    if not isinstance(result, str):
        return False
    try:
        data = json.loads(result)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, dict):
        if data.get("success") is False:
            return False
        if "exit_code" in data:
            try:
                return int(data.get("exit_code") or 0) == 0
            except (TypeError, ValueError):
                return False
        return data.get("success") is True or ("output" in data and not data.get("error"))
    success = _JSON_SUCCESS.search(result)
    if success and success.group(1) == "false":
        return False
    exit_match = _JSON_EXIT.search(result)
    if exit_match:
        return int(exit_match.group(1)) == 0
    return bool(success and success.group(1) == "true")


def _args(args: Any) -> dict:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def note_tool(state: Any, tool_name: str, args: Any, result: Any, *, status: str = "") -> None:
    """One committed tool result, in order: where the last edit and the last verification were."""
    seq = int(getattr(state, "_turn_seq", 0) or 0) + 1
    state._turn_seq = seq
    state._turn_tool_calls = int(getattr(state, "_turn_tool_calls", 0) or 0) + 1
    ok = _result_ok(result, status)
    parsed = _args(args)
    if tool_name in _MUTATING_TOOLS and ok:
        state._turn_last_mutation_seq = seq
        state._turn_had_related_call = True
        path = parsed.get("path") or parsed.get("file_path") or ""
        if path:
            state.files_changed.add(str(path))
    elif tool_name == "execute_code" and ok:
        state._turn_verify_seq, state._turn_verify_cmd = seq, "execute_code"
        state.unverified_note = ""
        state._turn_had_related_call = True
    elif tool_name == "terminal":
        command = str(parsed.get("command") or "")
        if ok and is_verification_command(command):
            state._turn_verify_seq, state._turn_verify_cmd = seq, command.strip()
            state.unverified_note = ""
        state._turn_had_related_call = True
    try:
        from .task_contract import maybe_open_from_tools

        maybe_open_from_tools(state)
    except Exception:
        logger.debug("task-contract tool trigger failed", exc_info=True)


def _short_names(files: list[str], limit: int = 6) -> str:
    names = [p.replace("\\", "/").rsplit("/", 1)[-1] for p in files]
    text = "、".join(names[:limit])
    return text + (f" 等 {len(names)} 个文件" if len(names) > limit else "")


def on_pre_verify(state: Any, *, attempt: int, changed_paths: list) -> Any:
    files = sorted({str(p) for p in (changed_paths or [])} | set(getattr(state, "files_changed", set()) or set()))
    if not files:
        return None
    last_edit = int(getattr(state, "_turn_last_mutation_seq", -1) or -1)
    verified_after = int(getattr(state, "_turn_verify_seq", -1) or -1) > last_edit
    names = ",".join(p.replace("\\", "/").rsplit("/", 1)[-1] for p in files)
    if verified_after:
        logger.info("[deliver-gate] GREEN files=%s verified_by=%s", names, getattr(state, "_turn_verify_cmd", ""))
        try:
            from .task_contract import close_contract

            close_contract(state, reason="delivered")
        except Exception:
            pass
        return None
    if attempt < _NUDGE_LIMIT:
        logger.info("[deliver-gate] RED files=%s nudge", names)
        # Pre-armed: the host may not call pre_verify again; a verification after the nudge clears it.
        state.unverified_note = f"未验证：本轮改了 {_short_names(files)}，没有跑验证。"
        listed = "\n".join(f"- `{p}`" for p in files[:8])
        criteria = ""
        try:
            from .task_contract import criteria_text

            criteria = criteria_text(state)
        except Exception:
            pass
        message = ("你这一轮改过文件，但改完之后没有跑任何验证（测试 / 构建 / lint / 运行脚本 / dryRun）。\n\n"
                   f"改动：\n{listed}\n\n先验证，或者在回答里写明没验证。如果验证不了，说清楚卡在哪，不要说“已经验证”。"
                   + (f"\n\n任务合同的完成标准：{criteria}" if criteria else ""))
        return {"action": "continue", "message": message}
    logger.info("[deliver-gate] RED files=%s final", names)
    state.unverified_note = f"未验证：本轮改了 {_short_names(files)}，没有跑验证。"
    return None


__all__ = ["is_verification_command", "note_tool", "on_pre_verify"]
