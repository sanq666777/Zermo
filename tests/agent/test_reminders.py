"""准点提醒：时间解析、一次性任务、到点标完成。"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent import reminders

NOW = datetime(2026, 12, 1, 14, 0, tzinfo=timezone(timedelta(hours=8)))


def _home(tmp_path, monkeypatch, name="profiles/zero") -> Path:
    home = tmp_path / name
    (home / "memories").mkdir(parents=True)
    (home / "cron").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _write(home: Path, *entries: str) -> None:
    (home / "memories" / "MEMORY.md").write_text("\n§\n".join(entries) + "\n", encoding="utf-8")


def test_relative_and_absolute_times():
    assert reminders.parse_when("5 分钟后提醒我喝水", {}, NOW) == NOW + timedelta(minutes=5)
    assert reminders.parse_when("半小时后叫我", {}, NOW) == NOW + timedelta(minutes=30)
    assert reminders.parse_when("明天 9:30 叫我起床", {}, NOW) == NOW.replace(
        day=2, hour=9, minute=30, second=0, microsecond=0)
    assert reminders.parse_when("明天上午 9 点叫我", {}, NOW) == NOW.replace(
        day=2, hour=9, minute=0, second=0, microsecond=0)
    assert reminders.parse_when("晚点提醒我", {}, NOW) is None
    assert reminders.parse_when("喝水", {"remind": "2026-12-01T21:05"}, NOW) == NOW.replace(
        hour=21, minute=5, second=0, microsecond=0)


def test_sync_schedules_one_shot_and_marks_done(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    # create_job refuses a one-shot more than 120s in the past, so anchor the test to real now.
    now = datetime.now().astimezone().replace(microsecond=0)
    when = (now + timedelta(minutes=5)).isoformat(timespec="minutes")
    _write(home,
           f"- 喝水 <!-- mem kind=event remind={when} scope=project -->",
           "- 晚点提醒我交稿 <!-- mem kind=event scope=project -->")

    outcome = reminders.sync(home, now=now)
    assert len(outcome["scheduled"]) == 1, outcome
    item = outcome["scheduled"][0]
    assert item["run_at"] == when and item["say"] == "喝水"
    assert outcome["ambiguous"] == ["晚点提醒我交稿"]

    jobs = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["name"] == "zero-remind-" + item["id"]
    assert job["repeat"]["times"] == 1 and job["no_agent"] is True
    assert job["schedule"]["kind"] == "once"
    assert job["script"] == f"zero_remind_{item['id']}.py"
    log = (home / "logs" / "remind.log").read_text(encoding="utf-8")
    assert f"[remind] scheduled id={item['id']} run_at={when}" in log

    # The same event does not schedule a second job on the next review.
    assert reminders.sync(home, now=now)["scheduled"] == []

    script = home / "scripts" / job["script"]
    # The generated script reconfigures stdout to UTF-8 (same as the cron runner's
    # Windows decoder), so decode the test capture the same way.
    run = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                         encoding="utf-8", env={"HERMES_HOME": str(home), "PATH": ""})
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "喝水"
    memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "done=1" in memory and f"remind={when}" in memory
    assert "[remind] fired id=" + item["id"] in (home / "logs" / "remind.log").read_text(encoding="utf-8")

    # Done events never schedule again.
    assert reminders.sync(home, now=now)["scheduled"] == []


def test_named_profile_gets_no_reminders(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch, name="profiles/director")
    _write(home, "- 喝水 <!-- mem kind=event remind=2026-12-01T14:05 -->")

    outcome = reminders.sync(home, now=NOW)

    assert outcome["scheduled"] == [] and outcome["ambiguous"] == []
    assert not (home / "cron" / "jobs.json").exists()
