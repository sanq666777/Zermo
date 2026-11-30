"""Phase 5 DEEP.md + sleep consolidation tests.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_memory_metabolism_phase5.py
"""

from __future__ import annotations

import gzip
import os
import shutil
import tempfile
from datetime import date
from pathlib import Path

SEP = "\n§\n"
DEEP = """# DEEP.md

## 上限
- MEMORY 2200 字 / USER 1375 字（硬）；单条 400 字。
- 每日记事保留 90 天；archive 保留 2 年，之后 gzip 进 archive/deep/。
"""


def _home(*, deep: str = DEEP):
    home = Path(tempfile.mkdtemp(prefix="hermes-deep-"))
    (home / "DEEP.md").write_text(deep, encoding="utf-8")
    (home / "memories").mkdir()
    return home


def _write(home: Path, *entries: str, name: str = "MEMORY.md") -> None:
    (home / "memories" / name).write_text(SEP.join(entries), encoding="utf-8")


def _read(home: Path, name: str = "MEMORY.md") -> list[str]:
    raw = (home / "memories" / name).read_text(encoding="utf-8")
    return [part.strip() for part in raw.split("§") if part.strip()]


def _archive_text(home: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in (home / "memories" / "archive").glob("*.md"))


def test_sleep_merges_duplicates_backs_up_and_archives():
    home = _home()
    try:
        old = "短剧封面用整张脸特写加高饱和滤镜"
        new = "短剧封面用整张脸特写加高饱和滤镜，点击率更高"
        _write(home, old, "发布账号：小红书主号 A", new)
        _write(home, "封面偏好：高饱和", "封面偏好：高饱和，别用灰调", name="USER.md")
        (home / "memories" / "MEMORY.md").stat()

        from agent.memory_metabolism import MemoryMetabolism

        result = MemoryMetabolism(home).run()
        assert result["ok"] and not result["dry_run"]
        assert result["backup"], result
        backup = Path(result["backup"])
        assert (backup / "MEMORY.md").exists() and (backup / "USER.md").exists() and (backup / "DEEP.md").exists()

        memory = _read(home)
        assert len(memory) == 2, memory
        assert new in memory and old not in memory
        assert len(_read(home, "USER.md")) == 1
        archived = _archive_text(home)
        assert old in archived and "reason=merged" in archived, archived
        assert (home / "memories" / "index.db").exists()
        assert list((home / "memories" / "reports").glob("*.md"))
        assert "merged" in archived
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_cap_demotes_weakest_non_protected():
    home = _home(deep=DEEP.replace("MEMORY 2200 字", "MEMORY 80 字"))
    try:
        core = "[核心] 真实发布必须先得到主人明确确认，测试一律 dryRun"
        facts = [f"项目{name}用{color}{thing}" for name, color, thing in (
            ("甲", "蓝色", "徽章"), ("乙", "红色", "横幅"), ("丙", "绿色", "图标"),
            ("丁", "黄色", "贴纸"), ("戊", "紫色", "边框"), ("己", "橙色", "角标"),
        )]
        _write(home, core, *facts)

        from agent.memory_metabolism import ENTRY_DELIMITER, MemoryMetabolism, entry_score

        result = MemoryMetabolism(home).run()
        after = _read(home)
        assert core in after, after
        assert len(after) < len(facts) + 1
        assert len(ENTRY_DELIMITER.join(after)) <= 80
        archived = _archive_text(home)
        assert "reason=over_cap" in archived, archived
        # whatever was kept outranks whatever was demoted
        kept_min = min(entry_score(e, {}) for e in after if not e.startswith("[核心]"))
        dropped = [line[2:].split("  <!--")[0] for line in archived.splitlines() if line.startswith("- ")]
        assert all(entry_score(d, {}) <= kept_min + 1e-9 for d in dropped), (kept_min, dropped)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_daily_retirement_and_archive_compression():
    home = _home()
    try:
        daily = home / "memories" / "daily"
        daily.mkdir()
        (daily / "2020-01-02.md").write_text("很久以前的流水\n还有第二行", encoding="utf-8")
        (daily / "2026-11-20.md").write_text("上周的流水", encoding="utf-8")
        archive = home / "memories" / "archive"
        archive.mkdir()
        (archive / "2019-01.md").write_text("# 记忆归档 2019-01\n\n- 旧事一条\n", encoding="utf-8")
        (archive / "2026-11.md").write_text("# 记忆归档 2026-11\n\n- 本月一条\n", encoding="utf-8")
        _write(home, "普通记忆")

        from agent.memory_metabolism import MemoryMetabolism

        result = MemoryMetabolism(home).run(today=date(2026, 11, 29))
        deep = archive / "deep"
        old_daily = deep / "daily-2020-01-02.md.gz"
        old_month = deep / "2019-01.md.gz"
        assert old_daily.exists() and old_month.exists(), list(deep.glob("*"))
        assert not (daily / "2020-01-02.md").exists()
        assert (daily / "2026-11-20.md").exists()
        assert not (archive / "2019-01.md").exists()
        assert (archive / "2026-11.md").exists()
        assert gzip.decompress(old_daily.read_bytes()).decode("utf-8").startswith("很久以前")
        assert len(result["daily_retired"]) == 1
        assert len(result["archives_compressed"]) == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_dry_run_touches_nothing():
    home = _home()
    try:
        old = "朋友圈封面用半张脸侧光"
        new = "朋友圈封面用半张脸侧光，背景留白"
        _write(home, old, new)
        before = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")

        from agent.memory_metabolism import MemoryMetabolism

        result = MemoryMetabolism(home).run(dry_run=True)
        assert result["dry_run"] and result["backup"] is None
        assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == before
        assert not (home / "memories" / "archive").exists()
        assert not (home / "memories" / "backups").exists()
        assert not (home / "memories" / "reports").exists()
        assert result["targets"]["memory"]["archives"] == 1
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_rules_parsed_from_deep_and_throttle():
    home = _home(deep="## 上限\n- MEMORY 1600 字 / USER 900 字；单条 300 字。\n"
                      "- 每日记事保留 30 天；archive 保留 1 年。\n")
    try:
        from agent.memory_metabolism import MemoryMetabolism, read_rules

        rules = read_rules(home)
        assert rules["memory_chars"] == 1600 and rules["user_chars"] == 900
        assert rules["entry_chars"] == 300
        assert rules["daily_retention_days"] == 30 and rules["archive_retention_years"] == 1

        _write(home, "一条记忆")
        engine = MemoryMetabolism(home)
        assert engine.due() is True
        engine.run()
        assert engine.due(min_hours=20) is False
        assert (home / "memories" / "metabolism.json").exists()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_the_pass_holds_the_same_locks_the_memory_tool_writes_through():
    """A write started while the pass is planning must wait, then land on top of the
    rewritten file instead of being overwritten by it."""
    import threading

    home = _home()
    previous = os.environ.get("HERMES_HOME")
    os.environ["HERMES_HOME"] = str(home)
    try:
        _write(home, "发布账号：小红书主号 A")
        from agent.memory_metabolism import MemoryMetabolism
        from tools.memory_tool_store import MemoryStore

        engine = MemoryMetabolism(home)
        entered, release = threading.Event(), threading.Event()
        original_plan = engine._plan_target

        def slow_plan(target, **kwargs):
            entered.set()
            release.wait(5)
            return original_plan(target, **kwargs)

        engine._plan_target = slow_plan
        worker = threading.Thread(target=engine.run)
        worker.start()
        assert entered.wait(5), "metabolism never started planning"

        done = threading.Event()

        def write_during_pass():
            MemoryStore().add("memory", "代谢期间写入的新条目 QX-9")
            done.set()

        threading.Thread(target=write_during_pass, daemon=True).start()
        assert not done.wait(0.4), "the write slipped in while the pass held the files"
        release.set()
        worker.join(10)
        assert not worker.is_alive()
        assert done.wait(10), "the write never landed after the pass"
        assert any("QX-9" in entry for entry in _read(home)), _read(home)
    finally:
        if previous is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = previous
        shutil.rmtree(home, ignore_errors=True)


def test_config_limits_override_deep_numbers():
    home = _home()
    try:
        (home / "config.yaml").write_text(
            "memory:\n  memory_char_limit: 100\n  user_char_limit: 80\n", encoding="utf-8")
        from agent.memory_metabolism import read_rules

        rules = read_rules(home)
        assert rules["memory_chars"] == 100, rules
        assert rules["user_chars"] == 80, rules
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_near_cap_sheds_to_seventy_five_percent():
    cap = 250
    home = _home(deep=f"## 上限\n- MEMORY {cap} 字 / USER 1375 字；单条 400 字。\n")
    try:
        entries = [
            "小红书主号 A 每周一检查登录状态和发布队列",
            "短剧封面只留两个字，压右下角，背景压暗",
            "视频号上传请求头必须补 Content-Length",
            "导演排站位先定人物位置，再写镜头和视线",
            "封面验收线：缩到 120px 还认得出主角和情绪",
            "错误提示要写清楚下一步做什么，不只说失败",
            "发布前一律 dryRun 演练，真发要主人明确说",
            "每日记事超过 12000 字就不再追加",
            "例子库外部卡片只读，反馈只记在自己的卡上",
            "记忆条目里不放账号密码和 Cookie",
        ]
        _write(home, *entries)
        from agent.memory_metabolism import ENTRY_DELIMITER, MemoryMetabolism

        before = len(ENTRY_DELIMITER.join(entries))
        assert before > cap * 0.9, before

        MemoryMetabolism(home).run()
        after = _read(home)
        used = len(ENTRY_DELIMITER.join(after))
        assert 0 < used <= int(cap * 0.75) + 5, used
        assert "reason=over_cap" in _archive_text(home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_soul_growth_sinks_earliest_ten_when_full():
    home = _home()
    try:
        soul = home / "SOUL.md"
        lines = ["# SOUL", "", "## 我是谁", "", "一个安静的人。", "", "## 长出来的东西", ""]
        lines += [f"- [2026-01-{index:02d}] 成长第{index}条：从一次纠正里学到的东西"
                  for index in range(1, 16)]
        soul.write_text("\n".join(lines) + "\n", encoding="utf-8")

        from agent.memory_metabolism import MemoryMetabolism

        result = MemoryMetabolism(home).run()
        assert result["soul_moved"] == 10, result
        text = soul.read_text(encoding="utf-8")
        assert "已沉入深海" in text and "archive/soul-" in text
        remaining = [line for line in text.splitlines() if line.strip().startswith("- ")]
        assert len(remaining) == 6, remaining  # 5 kept + the pointer line
        archive = list((home / "memories" / "archive").glob("soul-*.md"))
        assert len(archive) == 1
        archived = archive[0].read_text(encoding="utf-8")
        assert archived.count("成长第") == 10 and "成长第1条" in archived
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _main() -> int:
    failures = 0
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_main())
