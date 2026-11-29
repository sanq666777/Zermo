"""deep-sea plugin — Zero 的记忆代谢。

工具：
  deep_recall  从深海打捞旧对话（摘要 / 原话 / 日期）
  deep_status  深海容量、记忆用量、上次循环
  deep_run     手动跑一次：沉入 / 提纯 / 收缩
  deep_forget  删除一条深海记录（默认只预览）

后台：on_session_end 入队，on_session_delete 遗忘；空闲时自动跑深海循环。
"""

from __future__ import annotations

import logging

from .deep_sea import DeepSeaEngine

logger = logging.getLogger(__name__)


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


def _schema(name: str, description: str, properties: dict, required=None) -> dict:
    params: dict = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    params["additionalProperties"] = False
    return {"name": name, "description": description, "parameters": params}


RECALL_SCHEMA = _schema(
    "deep_recall",
    "从深海打捞旧对话和已经提纯的结论。日常上下文只有新近对话；要回忆很久以前发生的事、"
    "他以前拍板过的结论、某次踩过的坑时，先用这个词搜。中文短语可以直接搜（全文索引按字片段匹配），"
    "返回结论（facts）、摘要、他的原话、日期和 episode id。",
    {
        "query": _str("要搜的词或意思，例如“发布”“小红书”“生气”。留空则按重要度和时间列最近的。"),
        "limit": {"type": "integer", "description": "返回几条，默认 8，最多 20。"},
        "kind": {"type": "string", "enum": ["decision", "relationship", "method", "event", "routine"],
                 "description": "只看某一类：决定 / 关系 / 方法 / 事件 / 日常。"},
        "tag": _str("只看带某个标签的对话，例如“发布”“导演”。"),
        "since_days": {"type": "integer", "description": "只看最近多少天，0 表示不限。"},
    },
)

STATUS_SCHEMA = _schema(
    "deep_status",
    "查看深海状态：沉了多少段对话、记忆文件用了多少字、离上限还有多少、上次提纯和收缩的时间。",
    {},
)

RUN_SCHEMA = _schema(
    "deep_run",
    "手动跑一次深海循环。auto=沉入+提纯+（到期才）收缩；ingest=只沉入；distill=只提纯记忆；"
    "prune=只删已归档的旧会话（默认预览，confirm=true 才真删）；all=全跑。",
    {
        "mode": {"type": "string", "enum": ["auto", "ingest", "distill", "prune", "all"],
                 "description": "默认 auto。"},
        "max_sessions": {"type": "integer", "description": "这一轮最多沉入几段会话，默认 2，最多 10。"},
        "confirm": {"type": "boolean", "description": "prune 时是否真删；默认 false 只预览。"},
    },
)

FORGET_SCHEMA = _schema(
    "deep_forget",
    "从深海删掉一条记录（用户要求忘记某事时用）。默认只预览要删什么，confirm=true 才真删；"
    "删完不能恢复。",
    {
        "episode_id": _str("deep_recall 返回的 id。"),
        "confirm": {"type": "boolean", "description": "默认 false 只预览。"},
    },
    required=["episode_id"],
)

_TOOLS = (
    ("deep_recall", RECALL_SCHEMA, "tool_recall", "🌊"),
    ("deep_status", STATUS_SCHEMA, "tool_status", "📊"),
    ("deep_run", RUN_SCHEMA, "tool_run", "🌀"),
    ("deep_forget", FORGET_SCHEMA, "tool_forget", "🫧"),
)


def register(ctx) -> None:
    engine = DeepSeaEngine(ctx)

    for name, schema, method, emoji in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset="deep_sea",
            schema=schema,
            handler=getattr(engine, method),
            description=schema["description"],
            emoji=emoji,
        )

    ctx.register_hook("on_session_end", engine.on_session_end)
    ctx.register_hook("on_session_delete", engine.on_session_delete)

    try:
        ctx.register_command(
            "deepsea",
            handler=engine.command,
            description="深海记忆：status / run / ingest / distill / prune / recall / forget",
            args_hint="status|run|ingest|distill|prune|recall <词>|forget <id>",
        )
    except Exception as exc:
        logger.warning("deep-sea: command registration failed: %s", exc)

    try:
        interval = float(engine._config.get("interval_hours", 4))
        min_idle = float(engine._config.get("min_idle_hours", 0.5))
    except Exception:
        interval, min_idle = 4.0, 0.5
    ctx.register_idle_task(
        "loop",
        engine.idle_run,
        interval_hours=max(1.0, interval),
        min_idle_hours=min_idle,
        first_run="immediate",
    )
    logger.info("deep-sea plugin ready (interval=%sh, min_idle=%sh)", interval, min_idle)
