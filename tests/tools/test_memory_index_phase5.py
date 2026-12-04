"""Phase 5 memory foundation: file-first index, hand edits, conflicts, archive.

Run directly (no pytest in the packaged runtime):
    python tests/tools/test_memory_index_phase5.py
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

ENTRY_SEP = "\n§\n"

try:  # pytest is optional in the packaged runtime; the direct runner works without it.
    import pytest
except ImportError:  # pragma: no cover
    pytest = None

if pytest is not None:
    @pytest.fixture(autouse=True)
    def _isolated_home(monkeypatch, tmp_path):
        home = Path(tempfile.mkdtemp(prefix="hermes-mem-", dir=tmp_path))
        monkeypatch.setenv("HERMES_HOME", str(home))
        yield home
        shutil.rmtree(home, ignore_errors=True)


def _home() -> Path:
    existing = os.environ.get("HERMES_HOME", "")
    if existing and "hermes-mem-" in existing:
        Path(existing).mkdir(parents=True, exist_ok=True)
        return Path(existing)
    home = Path(tempfile.mkdtemp(prefix="hermes-mem-"))
    os.environ["HERMES_HOME"] = str(home)
    return home


def _memories(home: Path) -> Path:
    folder = home / "memories"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _write_memory(folder: Path, *entries: str) -> None:
    (folder / "MEMORY.md").write_text(ENTRY_SEP.join(entries) + "\n", encoding="utf-8")


def _store():
    from tools.memory_tool_store import MemoryStore

    store = MemoryStore()
    store.load_from_disk()
    return store


def test_named_profile_gets_no_now_line(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "director"
    (home / "memories").mkdir(parents=True)
    (home / "config.yaml").write_text("", encoding="utf-8")
    (home / "memories" / "MEMORY.md").write_text("小红书发布必须视频至少 10 秒\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    from tools.memory_tool_store import MemoryStore

    store = MemoryStore()
    store.load_from_disk()
    recalled = store.recall_context("小红书发布")
    assert "现在" not in recalled


def test_internal_prompt_is_not_the_processing_line():
    home = _home()
    _memories(home)
    store = _store()
    recalled = store.recall_context(
        "Review the conversation above and consider saving to memory or growth if appropriate.")
    assert "正在处理" not in recalled
    assert "Review the conversation" not in recalled


def test_hand_edit_and_deleted_index_rebuild():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "小红书发布必须视频至少 10 秒", "朋友圈封面用半张脸侧光")
    store = _store()
    recalled = store.recall_context("小红书发布")
    assert recalled.startswith("现在：")  # the 现在 line always rides along
    # Already frozen into the prompt, so no memory bullet is repeated.
    assert not any(line.startswith("- [") for line in recalled.splitlines())

    # Hand edit after load: the next load absorbs it into the index.
    _write_memory(folder, "小红书发布必须视频至少 10 秒", "朋友圈封面用半张脸侧光",
                  "视频号上传要带 Content-Length")
    store = _store()
    from agent.memory_index import MemoryIndex

    hits = MemoryIndex(folder).recall("Content-Length")
    assert hits and any("Content-Length" in hit.body for hit in hits), hits

    # Deleting the index loses nothing: recall rebuilds it from the files.
    (folder / "index.db").unlink()
    hits = MemoryIndex(folder).recall("视频号")
    assert hits and any("视频号" in hit.body for hit in hits), hits
    assert (folder / "index.db").exists()


def test_conflict_supersedes_and_archives_old_wording():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "短剧封面用整张脸特写加高饱和滤镜")
    store = _store()
    result = store.add("memory", "短剧封面用整张脸特写，加高饱和滤镜。")
    assert result["success"], result

    current = (folder / "MEMORY.md").read_text(encoding="utf-8")
    assert "，加高饱和滤镜。" in current
    assert current.count("§") == 0, current  # the old wording did not survive beside it

    archives = list((folder / "archive").glob("*.md"))
    assert archives, "superseded entry was not archived"
    archived = archives[0].read_text(encoding="utf-8")
    assert "短剧封面用整张脸特写加高饱和滤镜" in archived
    assert "reason=superseded" in archived

    from agent.memory_index import MemoryIndex

    active = MemoryIndex(folder).recall("短剧封面 高饱和滤镜", exclude=set(), limit=5)
    assert not any(hit.body == "短剧封面用整张脸特写加高饱和滤镜" and hit.status == "active"
                   for hit in active)


def test_protected_core_entry_is_not_silently_replaced():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "[核心] 真实发布必须先得到主人明确确认")
    store = _store()
    result = store.add("memory", "[核心] 真实发布必须先得到主人明确确认，测试只跑 dryRun")
    assert not result["success"], result
    assert "protected" in result["error"].lower()
    current = (folder / "MEMORY.md").read_text(encoding="utf-8")
    assert current.count("§") == 0  # nothing was added


def test_mid_session_write_and_daily_note_are_recalled():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "旧记忆：每周一整理发布计划")
    daily = folder / "daily"
    daily.mkdir()
    (daily / "2026-11-29.md").write_text("今天把封面点击率从 2.1% 拉到 6.4%。", encoding="utf-8")
    store = _store()

    assert store.add("memory", "量子测试代号 QX-9 放在东柜")["success"]
    recall = store.recall_context("量子测试代号")
    assert "QX-9" in recall, recall

    daily_recall = store.recall_context("封面点击率")
    assert "点击率" in daily_recall and "当日记事" in daily_recall, daily_recall


def test_archive_recall_is_labelled_obsolete():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "旧说法：封面用平铺群像")
    store = _store()
    assert store.add("memory", "旧说法：封面用平铺群像，点击率更高")["success"]
    recall = store.recall_context("平铺群像")
    assert "已过时" in recall, recall


def test_chinese_change_of_mind_supersedes_but_named_subjects_coexist():
    from agent.memory_index import find_conflict

    corrections = [
        ("他喜欢长回复，每段都写满", "他讨厌长回复，每段都写满"),
        ("回复我用中文，别夹英文", "回复我用英文，别夹中文"),
        ("发布前要先跟主人确认", "发布前不用跟主人确认"),
        ("10 秒内要出片", "20 秒内要出片"),
    ]
    for old, new in corrections:
        conflict = find_conflict([old], new)
        assert conflict is not None and not conflict["blocked"], (old, new, conflict)

    # Two servers are two facts, not a correction: the names are ASCII tokens.
    assert find_conflict(["服务器A跑nginx"], "服务器B跑nginx") is None


def test_narrower_restatement_does_not_replace_the_fuller_entry():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "服务器A跑nginx，端口 80，只对内网开放")
    store = _store()
    before = (folder / "MEMORY.md").read_text(encoding="utf-8")

    result = store.add("memory", "服务器A跑nginx")

    assert result["success"], result
    assert "covers" in result["message"].lower(), result
    assert (folder / "MEMORY.md").read_text(encoding="utf-8") == before
    archives = list((folder / "archive").glob("*.md")) if (folder / "archive").exists() else []
    assert archives == []


def test_recalled_entry_is_not_repeated_within_the_session():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "旧记忆：每周一整理发布计划")
    store = _store()
    assert store.add("memory", "量子测试代号 QX-9 放在东柜")["success"]

    first = store.recall_context("量子测试代号")
    assert "QX-9" in first, first
    second = store.recall_context("量子测试代号")
    assert "QX-9" not in second, second


def test_deep_archive_is_searchable_without_an_index():
    import gzip

    home = _home()
    folder = _memories(home)
    deep = folder / "archive" / "deep"
    deep.mkdir(parents=True)
    with gzip.open(deep / "daily-2026-05-01.md.gz", "wt", encoding="utf-8") as handle:
        handle.write("2026-05-01 流水\n"
                     "- 那天试着把封面改成半张脸侧光，点击率翻倍\n"
                     "- 无关的一行\n")

    from agent.memory_index import search_deep

    hits = search_deep(folder, "以前封面侧光那天的做法")
    assert hits and hits[0].source == "deep", hits
    assert "半张脸侧光" in hits[0].body
    assert search_deep(folder, "完全无关的另一个主题") == []
    # The deep sea is scanned in place; no index is built for it.
    assert not (folder / "index.db").exists()


def test_forget_cutoff_hides_deep_lines_from_before_the_reset():
    import gzip

    home = _home()
    folder = _memories(home)
    deep = folder / "archive" / "deep"
    deep.mkdir(parents=True)
    for name, text in (("daily-2026-05-01.md.gz", "- 封面侧光的老办法"),
                       ("daily-2026-07-01.md.gz", "- 封面侧光的新办法")):
        with gzip.open(deep / name, "wt", encoding="utf-8") as handle:
            handle.write(text + "\n")
    (folder / "forget.json").write_text(
        '{"forget_before": "2026-06-01T09:00:00", "reason": "memory_reset"}', encoding="utf-8")

    from agent.memory_index import search_deep

    bodies = [hit.body for hit in search_deep(folder, "封面侧光的办法", limit=5)]
    assert any("新办法" in body for body in bodies), bodies
    assert all("老办法" not in body for body in bodies), bodies


def test_added_entries_carry_kind_and_scope_metadata():
    home = _home()
    folder = _memories(home)
    store = _store()

    assert store.add("user", "他喜欢半夜剪片")["success"]
    assert store.add("memory", "以后发布前先跑 dryRun 演练")["success"]

    user_raw = (folder / "USER.md").read_text(encoding="utf-8")
    memory_raw = (folder / "MEMORY.md").read_text(encoding="utf-8")
    assert "<!-- mem" in user_raw and "kind=preference" in user_raw and "scope=user" in user_raw
    assert "<!-- mem" in memory_raw and "kind=decision" in memory_raw and "scope=project" in memory_raw
    # The comment is bookkeeping, not part of the entry the tool exposes.
    assert store._entries_for("user") == ["他喜欢半夜剪片"]
    assert store._entries_for("memory") == ["以后发布前先跑 dryRun 演练"]

    # A rewrite keeps the comment instead of dropping it.
    assert store.replace("user", "半夜剪片", "他喜欢凌晨剪片")["success"]
    assert "scope=user" in (folder / "USER.md").read_text(encoding="utf-8")


def test_rebuild_keeps_learned_use_counts():
    home = _home()
    folder = _memories(home)
    entry = "发布前先跑 dryRun 演练"
    _write_memory(folder, entry)

    from agent.memory_index import MemoryIndex

    index = MemoryIndex(folder)
    assert index.ensure()
    hits = index.recall("dryRun 演练")
    assert hits, "entry should be recallable"
    index.record_use([hits[0].rowid] * 3)

    # A new entry changes the files, so the next ensure() rebuilds from scratch.
    _write_memory(folder, entry, "另一条新记忆")
    assert index.ensure()

    import sqlite3

    conn = sqlite3.connect(str(folder / "index.db"))
    try:
        count = conn.execute("SELECT use_count FROM entries WHERE body=?", (entry,)).fetchone()
    finally:
        conn.close()
    assert count is not None and count[0] == 3, count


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
        finally:
            home = os.environ.get("HERMES_HOME", "")
            if home and Path(home).exists() and "hermes-mem-" in home:
                shutil.rmtree(home, ignore_errors=True)
            os.environ.pop("HERMES_HOME", None)
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_main())


def test_query_filler_words_do_not_count_as_topic():
    from agent.memory_index import query_tokens

    tokens = query_tokens("我们项目那个接口是什么格式")
    assert "接口" in tokens and "格式" in tokens
    assert not {"我们", "那个", "什么", "是什"} & set(tokens)
    # All filler: still searches on something.
    assert query_tokens("什么")


def test_recall_skips_lines_that_share_only_filler(tmp_path):
    from agent.memory_index import MemoryIndex

    memories = tmp_path / "memories"
    memories.mkdir()
    (memories / "MEMORY.md").write_text(
        "我们周末什么都没做，就在家看电影\n§\n项目接口返回统一包一层 code data msg\n", encoding="utf-8")
    hits = MemoryIndex(memories).recall("我们项目那个接口是什么格式", limit=3)
    bodies = [hit.body for hit in hits]
    assert any("code data msg" in body for body in bodies)
    assert not any("看电影" in body for body in bodies)
