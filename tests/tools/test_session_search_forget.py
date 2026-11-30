"""A memory reset forgets transcripts too: reading/scrolling by id must respect the line."""

from __future__ import annotations

import json
import time

import pytest

from persistence_assembly import open_persistence, open_persistence_reader, profile_scope
from tests.fixtures.storage_holder import raw_holder
from tests.fixtures.storage_seed import seed_messages, seed_session
from tools.session_search_tool import _dispatch


def _seed(db, session_id: str, started_at: int) -> int:
    seed_session(db, session_id, "cli")
    raw_holder(db)._execute_write(lambda conn: conn.execute(
        "UPDATE sessions SET started_at = ? WHERE id = ?", (started_at, session_id)))
    ids = seed_messages(db, session_id, {"role": "user", "content": "重置前说的话"},
                        {"role": "assistant", "content": "重置前的回答"})
    return ids[0]


def _read(persistence, sid: str, floor: int | None) -> dict:
    return json.loads(_dispatch("", None, 3, persistence, None, sid, None, 5, None, None,
                                "adaptive", forget_after_ts=floor))


def _scroll(persistence, sid: str, anchor: int, floor: int | None) -> dict:
    return json.loads(_dispatch("", None, 3, persistence, None, sid, anchor, 5, None, None,
                                "adaptive", forget_after_ts=floor))


@pytest.fixture
def store(tmp_path):
    with open_persistence(profile_scope(home=tmp_path), eager=True) as handle:
        yield handle


@pytest.fixture
def reader(tmp_path, store):
    with open_persistence_reader(tmp_path) as handle:
        yield handle


def test_read_before_the_forget_line_is_refused(store, reader):
    now = int(time.time())
    _seed(store, "s_old", now - 10000)
    payload = _read(reader, "s_old", now - 5000)
    assert payload["success"] is False
    assert "已遗忘" in payload["error"]


def test_scroll_before_the_forget_line_is_refused(store, reader):
    now = int(time.time())
    anchor = _seed(store, "s_old", now - 10000)
    payload = _scroll(reader, "s_old", anchor, now - 5000)
    assert payload["success"] is False
    assert "已遗忘" in payload["error"]


def test_sessions_after_the_line_still_read_normally(store, reader):
    now = int(time.time())
    anchor = _seed(store, "s_new", now - 100)
    assert _read(reader, "s_new", now - 5000)["success"] is True
    assert _scroll(reader, "s_new", anchor, now - 5000)["success"] is True


def test_no_line_keeps_old_sessions_readable(store, reader):
    now = int(time.time())
    _seed(store, "s_old", now - 10000)
    assert _read(reader, "s_old", None)["success"] is True
