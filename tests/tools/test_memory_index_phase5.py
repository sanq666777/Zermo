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


def test_hand_edit_and_deleted_index_rebuild():
    home = _home()
    folder = _memories(home)
    _write_memory(folder, "小红书发布必须视频至少 10 秒", "朋友圈封面用半张脸侧光")
    store = _store()
    assert store.recall_context("小红书发布") == ""  # already frozen into the prompt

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
