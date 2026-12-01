"""Seed scripts: the no-model wake gate and the once-a-day nearby probe."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "data" / "seed" / "scripts"


def _run(script: str, home: Path, extra_path: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update({"HERMES_HOME": str(home), "PYTHONIOENCODING": "utf-8"})
    if extra_path is not None:
        env["PYTHONPATH"] = str(extra_path) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script)], capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=60)


def test_gate_skips_without_a_model_and_wakes_with_one(tmp_path):
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True)

    skipped = _run("heartbeat_gate.py", home)
    assert json.loads(skipped.stdout.strip().splitlines()[-1]) == {
        "wakeAgent": False, "reason": "no_model"}
    assert "[heartbeat] skipped reason=no_model" in (
        home / "logs" / "heartbeat.log").read_text(encoding="utf-8")

    (home / "config.yaml").write_text("model:\n  provider: magpie\n  default: test-model\n",
                                      encoding="utf-8")
    woke = _run("heartbeat_gate.py", home)
    assert json.loads(woke.stdout.strip().splitlines()[-1]) == {"wakeAgent": True}


def test_nearby_searches_once_a_day_and_keeps_matching_hits(tmp_path):
    home = tmp_path / "home"
    (home / "shared").mkdir(parents=True)
    (home / "memories").mkdir(parents=True)
    (home / "logs").mkdir(parents=True)
    (home / "shared" / "USER.md").write_text("常驻深圳，关注 AI\n", encoding="utf-8")

    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "ddgs.py").write_text(
        "class DDGS:\n"
        "    def __init__(self, *args, **kwargs):\n"
        "        pass\n"
        "    def text(self, query, region=None, max_results=5):\n"
        "        assert '深圳' in query and 'AI' in query, query\n"
        "        return [\n"
        "            {'title': '深圳 AI 大会', 'href': 'https://example.com/a',\n"
        "             'body': '深圳人工智能大会 12 月举行'},\n"
        "            {'title': '无关内容', 'href': 'https://example.com/b', 'body': '别的'},\n"
        "        ]\n", encoding="utf-8")

    first = _run("heartbeat_probe.py", home, extra_path=fake)
    assert "[nearby] city=深圳 hits=2 kept=1" in first.stdout, first.stdout
    assert "https://example.com/a" in first.stdout and "example.com/b" not in first.stdout
    state = json.loads((home / "memories" / "nearby.json").read_text(encoding="utf-8"))
    assert state["city"] == "深圳" and len(state["items"]) == 1
    assert "[nearby] city=深圳 hits=2 kept=1" in (
        home / "logs" / "heartbeat.log").read_text(encoding="utf-8")

    # Same day, no search backend needed: the cached answer is reused unchanged.
    second = _run("heartbeat_probe.py", home)
    assert second.stdout == first.stdout


def test_nearby_skips_without_a_city(tmp_path):
    home = tmp_path / "home"
    (home / "shared").mkdir(parents=True)
    (home / "memories").mkdir(parents=True)
    (home / "logs").mkdir(parents=True)
    (home / "shared" / "USER.md").write_text("还没有积累。\n", encoding="utf-8")

    run = _run("heartbeat_probe.py", home)

    assert "[nearby]" not in run.stdout
    assert "[nearby] skipped reason=no_city" in (
        home / "logs" / "heartbeat.log").read_text(encoding="utf-8")
