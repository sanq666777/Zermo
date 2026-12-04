"""Zero fork: session-level timing for the composer's usage line.

Sums what the agent already measures: each API call's duration (model time), the time to its
first streamed chunk (TTFT), and each tool's run time. Nothing is estimated; a figure with no
samples is left out of the usage payload."""

from __future__ import annotations

import time
from typing import Any


def note_api_call(agent: Any, api_duration: float) -> None:
    try:
        duration = float(api_duration)
        if not 0 < duration < 86_400:
            return
        agent.zero_model_seconds = float(getattr(agent, "zero_model_seconds", 0.0) or 0.0) + duration
        first = getattr(agent, "_last_api_first_chunk_at", None)
        if isinstance(first, (int, float)):
            ttft = float(first) - (time.time() - duration)
            if 0 <= ttft <= duration:
                agent.zero_ttft_sum = float(getattr(agent, "zero_ttft_sum", 0.0) or 0.0) + ttft
                agent.zero_ttft_count = int(getattr(agent, "zero_ttft_count", 0) or 0) + 1
    except Exception:
        pass


def note_tool_run(agent: Any, seconds: float) -> None:
    try:
        value = float(seconds)
        if 0 <= value < 86_400:
            agent.zero_tool_seconds = float(getattr(agent, "zero_tool_seconds", 0.0) or 0.0) + value
    except Exception:
        pass


def timing_fields(agent: Any) -> dict:
    out: dict = {}
    try:
        model = float(getattr(agent, "zero_model_seconds", 0.0) or 0.0)
        tool = float(getattr(agent, "zero_tool_seconds", 0.0) or 0.0)
        count = int(getattr(agent, "zero_ttft_count", 0) or 0)
        if model > 0:
            out["model_seconds"] = round(model, 1)
        if tool > 0:
            out["tool_seconds"] = round(tool, 1)
        if count > 0:
            out["ttft_avg_s"] = round(float(getattr(agent, "zero_ttft_sum", 0.0) or 0.0) / count, 2)
    except Exception:
        pass
    return out
