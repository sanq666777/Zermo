"""交付闸门：改过文件、模型准备收尾时，用纯代码检查这一轮有没有跑过验证。

接在官方的 ``pre_verify`` 收尾点（``agent/turn_stop_gates.py``）上，不另造一套循环：

- 本轮有文件改动、且改动之后没跑过验证类命令（测试 / 构建 / lint / 运行脚本 / dryRun）
  → RED，返回一句 continue 提醒，最多推 ``min(1, max_verify_nudges())`` 次；
- 推完还是没验证 → 放行，但由代码在回答末尾追加一行「未验证：改了哪些文件」，不靠模型自觉；
- 每次判定都记 ``[deliver-gate] RED/GREEN files=... verified_by=...``。

这里只记录工具结果和做判断，不运行任何命令。工具结果由 ``agent/tool_executor.py``
的 ``_commit_tool_result`` 逐条送进来（``note_tool_outcome``），所以顺序（改动之后
才跑的验证）是可判定的。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# 同一轮里允许的提醒次数：按需求只推 1 次（官方配置为 0 时也不推）。
_GATE_NUDGE_LIMIT = 1

_VERIFY_PATTERNS = (
    re.compile(r"\bpytest\b"),
    re.compile(r"\bpy\.test\b"),
    re.compile(r"\bunittest\b"),
    re.compile(r"\btox\b"),
    re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|build|lint|typecheck|check)\b"),
    re.compile(r"\bgo\s+(?:test|build|vet)\b"),
    re.compile(r"\bcargo\s+(?:test|build|check|clippy)\b"),
    re.compile(r"\b(?:tsc|mypy|pyright|ruff|eslint|flake8|pylint|black|prettier|vitest|jest|playwright|cypress)\b"),
    re.compile(r"\bmake\b"),
    re.compile(r"\bcmake\s+--build\b"),
    re.compile(r"\bgradlew?\b"),
    re.compile(r"\bmvn\b"),
    re.compile(r"\bdotnet\s+(?:test|build)\b"),
    re.compile(r"\bhermes\s+verify\b"),
    re.compile(r"dry[-_]?run"),
    re.compile(r"--check\b"),
    # 运行脚本：python foo.py / node x.js / bash test.sh / python -c ... / node -e ...
    re.compile(r"\b(?:python|py|node|bash|sh|pwsh|powershell)\b[^\n]*\.(?:py|js|mjs|cjs|ts|sh|ps1|bat)\b"),
    re.compile(r"\b(?:python|py|node)\b\s+-[ce]\b"),
)
# 纯读取/查看类命令不算验证，即使文本里恰好带了文件名。
_NON_VERIFY_HEAD = re.compile(r"^\s*(?:ls|dir|cat|type|head|tail|less|more|grep|rg|find|git\s+(?:status|diff|log|show))\b")

_JSON_EXIT = re.compile(r'"exit_code"\s*:\s*(-?\d+)')
_JSON_SUCCESS = re.compile(r'"success"\s*:\s*(true|false)')


def is_verification_command(command: Any) -> bool:
    """命令文本是否属于验证类（测试 / 构建 / lint / 运行脚本 / dryRun）。"""
    text = str(command or "").strip()
    if not text:
        return False
    if _NON_VERIFY_HEAD.match(text):
        return False
    return any(pattern.search(text) for pattern in _VERIFY_PATTERNS)


def _result_ok(result: Any) -> bool:
    """工具结果是否成功。先按 JSON 解析；被 guardrail 提示追加过内容时再退回正则。"""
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
        if data.get("success") is True:
            return True
        if data.get("error"):
            return False
        return "output" in data
    success = _JSON_SUCCESS.search(result)
    if success and success.group(1) == "false":
        return False
    exit_match = _JSON_EXIT.search(result)
    if exit_match:
        return int(exit_match.group(1)) == 0
    return bool(success and success.group(1) == "true")


def _command_of(tool_name: str, args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    if tool_name == "terminal":
        return str(args.get("command") or "")
    if tool_name == "execute_code":
        return "execute_code"
    return ""


def note_tool_outcome(agent: Any, tool_name: str, args: Any, result: Any, *, is_error: bool,
                      blocked: bool = False) -> None:
    """每条已提交的工具结果调用一次：记轮内序号、改动位置、验证命令位置。"""
    seq = int(getattr(agent, "_turn_seq", 0) or 0) + 1
    agent._turn_seq = seq
    agent._turn_tool_calls = int(getattr(agent, "_turn_tool_calls", 0) or 0) + 1

    if not blocked:
        try:
            from agent.tool_result_classification import (
                FILE_MUTATING_TOOL_NAMES, file_mutation_result_landed,
            )

            if tool_name in FILE_MUTATING_TOOL_NAMES and not is_error and file_mutation_result_landed(tool_name, result):
                agent._turn_last_mutation_seq = seq
                agent._turn_had_related_call = True
        except Exception:
            logger.debug("deliver-gate mutation bookkeeping failed", exc_info=True)

        command = _command_of(tool_name, args)
        if command and _result_ok(result):
            if tool_name == "execute_code":
                agent._turn_verify_seq = seq
                agent._turn_verify_cmd = "execute_code"
                agent._turn_had_related_call = True
            elif is_verification_command(command):
                agent._turn_verify_seq = seq
                agent._turn_verify_cmd = command.strip()
                agent._turn_had_related_call = True
            elif tool_name == "terminal":
                agent._turn_had_related_call = True

    try:
        from agent.task_contract import maybe_open_from_tools
        maybe_open_from_tools(agent)
    except Exception:
        logger.debug("task-contract tool trigger failed", exc_info=True)


def evaluate(agent: Any) -> dict[str, Any]:
    """本轮交付判定：``status`` 为 ``green`` / ``red`` / ``skip``。"""
    # 只认本轮真实提交过的写文件工具结果（``note_tool_outcome`` 记的序号）；
    # 测试里直接塞 ``_turn_file_mutation_paths`` 没有工具调用，不算改动。
    last_mutation = int(getattr(agent, "_turn_last_mutation_seq", -1) or -1)
    files = sorted(str(path) for path in (getattr(agent, "_turn_file_mutation_paths", set()) or []) if path)
    if last_mutation < 0 or not files:
        return {"status": "skip", "files": [], "verified_by": ""}
    verify_seq = int(getattr(agent, "_turn_verify_seq", -1) or -1)
    verified_by = str(getattr(agent, "_turn_verify_cmd", "") or "")
    if verify_seq > last_mutation and verified_by:
        return {"status": "green", "files": files, "verified_by": verified_by}
    return {"status": "red", "files": files, "verified_by": ""}


def _short_names(files: list[str], limit: int = 6) -> str:
    names = [path.replace("\\", "/").rsplit("/", 1)[-1] for path in files]
    shown = names[:limit]
    text = "、".join(shown)
    if len(names) > limit:
        text += f" 等 {len(names)} 个文件"
    return text


def _nudge_message_for(agent: Any, files: list[str]) -> str:
    listed = "\n".join(f"- `{path}`" for path in files[:8])
    if len(files) > 8:
        listed += f"\n- ... 另有 {len(files) - 8} 个"
    criteria = ""
    try:
        from agent.task_contract import criteria_text
        criteria = criteria_text(agent)
    except Exception:
        criteria = ""
    if criteria:
        criteria = f"\n\n任务合同的完成标准：{criteria}"
    return (
        "[System: 你这一轮改过文件，但改完之后没有跑任何验证（测试 / 构建 / lint / 运行脚本 / dryRun）。\n\n"
        f"改动：\n{listed}\n\n"
        "先验证，或者在回答里写明没验证。如果验证不了，说清楚卡在哪，不要说“已经验证”。"
        f"{criteria}]"
    )


def unverified_line(files: list[str]) -> str:
    return f"未验证：本轮改了 {_short_names(files)}，没有跑验证。"


def evaluate_stop(agent: Any) -> tuple[str | None, str | None]:
    """收尾点调用：返回 ``(continue 提醒, 追加到回答末尾的行)``，最多只有一个非空。"""
    verdict = evaluate(agent)
    if verdict["status"] == "skip":
        return None, None
    files = verdict["files"]
    files_text = ",".join(path.replace("\\", "/").rsplit("/", 1)[-1] for path in files) or "-"
    if verdict["status"] == "green":
        logger.info("[deliver-gate] GREEN files=%s verified_by=%s", files_text, verdict["verified_by"])
        try:
            from agent.task_contract import close_contract
            close_contract(agent, reason="delivered")
        except Exception:
            logger.debug("task-contract close after delivery failed", exc_info=True)
        return None, None

    nudges = int(getattr(agent, "_deliver_gate_nudges", 0) or 0)
    limit = _GATE_NUDGE_LIMIT
    try:
        from agent.verify_hooks import max_verify_nudges
        limit = min(_GATE_NUDGE_LIMIT, max(0, int(max_verify_nudges())))
    except Exception:
        pass
    if nudges < limit and not getattr(agent, "_deliver_gate_note_emitted", False):
        logger.info("[deliver-gate] RED files=%s verified_by=none nudge=1", files_text)
        return _nudge_message_for(agent, files), None
    if not getattr(agent, "_deliver_gate_note_emitted", False):
        agent._deliver_gate_note_emitted = True
        logger.info("[deliver-gate] RED files=%s verified_by=none final=1", files_text)
        return None, unverified_line(files)
    logger.info("[deliver-gate] RED files=%s verified_by=none final=1 repeated=1", files_text)
    return None, None


__all__ = [
    "evaluate", "evaluate_stop", "is_verification_command", "note_tool_outcome", "unverified_line",
]
