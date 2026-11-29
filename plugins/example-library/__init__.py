"""example-library plugin — Zero 的例子库。

工具：
  example_recall    按意思/领域翻 2-3 张真实案例（含反例和理由）
  example_add       收一张新例子：场景/问题/反例/正例/为什么/来源
  example_feedback  记一次“这次有没有帮上忙”，权重据此升降
  example_status    库里有多少张、哪些领域、权重最高的几张

自动：会话结束导入 inbox/*.jsonl；用户明确要例子时，pre_llm_call 注入最多两张。
"""

from __future__ import annotations

import logging

from .library import ExampleLibrary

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
    "example_recall",
    "从例子库翻以前真实发生过的案例。每张卡带场景、问题、反例、正例、为什么、来源——"
    "讲的是理由和当时的选择，不是条款。遇到和以前类似的任务、或要判断“这么做行不行”时，先翻 2-3 张；"
    "翻完在回答里用上其中的理由。",
    {
        "query": _str("任务或情境，例如“导演讲戏怎么安排站位”“小红书标题被拒”。"),
        "domain": _str("领域，例如“导演”“发布”。留空搜全部。"),
        "limit": {"type": "integer", "description": "翻几张，默认 3，最多 10。"},
        "include_retired": {"type": "boolean", "description": "是否连退休的旧例子一起翻，默认 false。"},
    },
)

ADD_SCHEMA = _schema(
    "example_add",
    "收一张新例子。只有“正例”和“为什么”是必填——没有理由的例子教不会东西；"
    "反例和场景能写就写，它们让理由变得可辨认。",
    {
        "scene": _str("当时是什么场景/任务。"),
        "problem": _str("要解决的具体问题。"),
        "anti": _str("反例：当时差点这么做，或别人这么做失败了，为什么不行。"),
        "example": _str("正例：实际有效的那次做法。"),
        "why": _str("为什么这样有效/那样无效，讲因果，不写通用规矩。"),
        "source": _str("来源：哪次会话、哪条反馈、谁说的。"),
        "domain": _str("领域，例如“导演”“发布”“记忆”。"),
    },
    required=["example", "why"],
)

FEEDBACK_SCHEMA = _schema(
    "example_feedback",
    "给一张用过的例子记一次结果。帮上忙就升权重，帮倒忙就降；降到底会退休但不会删，"
    "以后需要还能翻出来。别凭感觉每天刷，只在真的用了之后记。",
    {
        "example_id": {"type": "integer", "description": "例子库返回的 #id。"},
        "verdict": {"type": "string", "enum": ["helpful", "unhelpful"], "description": "这次有没有帮上忙。"},
        "note": _str("可选：具体帮上/没帮上在哪。"),
    },
    required=["example_id", "verdict"],
)

STATUS_SCHEMA = _schema(
    "example_status",
    "看例子库的家底：总共多少张、多少张还在用、各领域分布、权重最高的几张。",
    {},
)

_TOOLS = (
    ("example_recall", RECALL_SCHEMA, "tool_recall", "📚"),
    ("example_add", ADD_SCHEMA, "tool_add", "🗂"),
    ("example_feedback", FEEDBACK_SCHEMA, "tool_feedback", "⚖️"),
    ("example_status", STATUS_SCHEMA, "tool_status", "📈"),
)


def register(ctx) -> None:
    library = ExampleLibrary(ctx)

    for name, schema, method, emoji in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset="example_library",
            schema=schema,
            handler=getattr(library, method),
            description=schema["description"],
            emoji=emoji,
        )

    ctx.register_hook("pre_llm_call", library.pre_llm_call)
    ctx.register_hook("on_session_end", library.on_session_end)

    try:
        ctx.register_command(
            "examples",
            handler=library.command,
            description="例子库：直接跟上任务/情境就翻例子；留空看家底。",
            args_hint="<任务或情境>",
        )
    except Exception as exc:
        logger.warning("example-library: command registration failed: %s", exc)

    logger.info("example-library plugin ready")
