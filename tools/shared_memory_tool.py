"""shared_memory — 所有机器人共用的文件层共享记忆。

画像靠相处积累（profile_add）；名册自动生成；每个机器人写自己的对接笔记；
共享规矩只有主人在明确同意后让 Zero 应用，其他机器人只能提议。
"""

from __future__ import annotations

import json
from typing import Any

from agent.shared_memory import SharedMemory
from tools.registry import registry

SCHEMA = {
    "name": "shared_memory",
    "description": (
        "读写所有机器人共用的共享记忆：主人画像、机器人名册、共享规矩、各自的对接笔记。"
        "合作前先 show 看名册和笔记，知道谁负责什么。画像靠相处积累，用 profile_add 追加观察；"
        "写对接笔记用 note；改共享规矩只能 propose，等主人明确同意后由 Zero 用 apply。"
        "不能改别的机器人的记忆。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["show", "note", "profile_add", "profile_replace", "propose", "apply"],
                "description": (
                    "show=看共享记忆；note=写自己的对接笔记；profile_add=给主人画像补一条观察；"
                    "profile_replace=整体重写画像（只有 Zero，且要主人同意）；"
                    "propose=提议改共享规矩；apply=应用共享规矩（只有 Zero，且要主人同意）。"
                ),
            },
            "text": {"type": "string", "description": "笔记正文 / 观察 / 新规矩内容。profile_add 一条不超过 1000 字。"},
            "topic": {"type": "string", "description": "笔记主题（可选），例如“导演接手”“发布排期”。"},
            "target": {"type": "string", "enum": ["rules"], "description": "propose/apply 的目标，目前只有 rules。"},
            "reason": {"type": "string", "description": "提议改规矩的理由。"},
            "proposal": {"type": "string", "description": "apply 时直接应用某条提议的 id（先用 show 的 proposals 查）。"},
            "confirm": {"type": "boolean", "description": "默认 false 只预览；主人明确同意后才传 true。apply/profile_replace 还会弹主人审批。"},
            "section": {
                "type": "string",
                "enum": ["all", "user", "reference", "rules", "roster", "notes", "proposals"],
                "description": "show 只看某一块；默认 all。",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}


def shared_memory_tool(action: str = "", text: str = "", topic: str = "", target: str = "",
                       reason: str = "", proposal: str = "", confirm: bool = False,
                       section: str = "all", task_id: str = "default") -> str:
    try:
        memory = SharedMemory()
        action = (action or "").strip().lower()
        if action == "show":
            return _json(memory.show(section))
        if action == "note":
            return _json(memory.note(text, topic=topic))
        if action == "profile_add":
            return _json(memory.profile_add(text))
        if action == "profile_replace":
            return _json(memory.profile_replace(text, confirm=confirm))
        if action == "propose":
            return _json(memory.propose(target, text, reason=reason))
        if action == "apply":
            return _json(memory.apply(target=target, content=text, proposal=proposal, confirm=confirm))
        return _json({"ok": False, "error": f"不认识的 action：{action or '(空)'}"})
    except Exception as exc:  # noqa: BLE001
        return _json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


registry.register(
    name="shared_memory",
    toolset="shared_memory",
    schema=SCHEMA,
    handler=lambda args, **kw: shared_memory_tool(
        action=args.get("action", ""),
        text=args.get("text", ""),
        topic=args.get("topic", ""),
        target=args.get("target", ""),
        reason=args.get("reason", ""),
        proposal=args.get("proposal", ""),
        confirm=bool(args.get("confirm", False)),
        section=args.get("section", "all"),
        task_id=kw.get("task_id", "default"),
    ),
    description=SCHEMA["description"],
    emoji="🧠",
)
