# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core 13: the session message id leaves the core sessions table. Every other session row, and every row that points at a
session, survives the rebuild. A file that still needs the fluxer set's copy is refused before anything is written."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from pathlib import Path

import pytest

from lamppost.app import open_database
from lamppost.store.db import Database, DatabaseRefused
from tests.migration_util import open_at
from tests.v10_fixture import seed_v10

SESSION_COLUMNS = ("id, card_id, guild_id, channel_id, starts_at, ends_at, proposer_id, location_text, seats, "
                   "recurrence, series_id, next_posted, state, closed_at, moved, headsup_sent, created_at, scope_sub_id")


def _migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_at(path, monkeypatch, core=13, extra={"fluxer": 2}).close()


def _count(path: Path, sql: str) -> int:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return int(c.execute(sql).fetchone()[0])


def test_the_session_message_id_moves_to_the_binding_table_and_leaves_sessions(tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT session_id, message_id FROM fluxer_session_message").fetchall() == [
            (rows.session_id, rows.session_message_id)]
        columns = {row[1] for row in c.execute("PRAGMA table_info(sessions)")}
        indexes = {row[1] for row in c.execute("PRAGMA index_list(sessions)")}
        assert c.execute("PRAGMA user_version").fetchone() == (13,)
    assert "message_id" not in columns
    assert "sessions_message" not in indexes
    assert {"sessions_card_state", "sessions_series", "sessions_scope"} <= indexes


def test_the_rsvps_presence_mirrors_and_poll_links_to_the_session_are_kept(tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        # The seed leaves the poll open with no session; a session link needs a closed poll with its winner.
        c.execute("UPDATE polls SET state = 'closed', closed_at = 1, outcome = 'winner', winner_option_id = 1, session_id = ? "
                  "WHERE id = ?", (rows.session_id, rows.poll_id))
        c.commit()
    before = (_count(path, "SELECT COUNT(*) FROM rsvps WHERE session_id = 1"),
              _count(path, "SELECT COUNT(*) FROM rsvp_reaction WHERE session_id = 1"),
              _count(path, "SELECT COUNT(*) FROM mirror_message WHERE session_id = 1"),
              _count(path, "SELECT COUNT(*) FROM polls WHERE session_id = 1"))

    _migrate(path, monkeypatch)

    after = (_count(path, "SELECT COUNT(*) FROM rsvps WHERE session_id = 1"),
             _count(path, "SELECT COUNT(*) FROM rsvp_reaction WHERE session_id = 1"),
             _count(path, "SELECT COUNT(*) FROM mirror_message WHERE session_id = 1"),
             _count(path, "SELECT COUNT(*) FROM polls WHERE session_id = 1"))
    assert before == after == (1, 1, 1, 1)
    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("SELECT session_id FROM polls WHERE id = 1").fetchone() == (rows.session_id,)


def test_every_other_session_column_survives_the_rebuild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        before = c.execute(f"SELECT {SESSION_COLUMNS} FROM sessions ORDER BY id").fetchall()

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute(f"SELECT {SESSION_COLUMNS} FROM sessions ORDER BY id").fetchall() == before
        assert before


def test_a_v12_file_opened_without_extra_sets_is_refused_and_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                       caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=12, extra={"fluxer": 1}).close()
    before = (path.read_bytes(), path.stat().st_mtime_ns)

    # Opening without the fluxer set is refused before anything is written. The fluxer row is a component this open does
    # not know, so the refusal is the newer-schema one, and the file is left as it was.
    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseRefused) as info:
        Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert path.read_bytes() == before[0] and path.stat().st_mtime_ns == before[1]
    assert sorted(p.name for p in tmp_path.glob("*.pre-v*")) == ["panel.db.pre-v11"]


def test_a_v10_file_opened_without_extra_sets_is_refused_and_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                       caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir()))

    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseRefused):
        Database.open(path, ())

    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir())) == before
    assert list(tmp_path.glob("*.pre-v*")) == []


def test_a_v10_file_migrates_through_open_database_to_the_latest_schema(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    open_database(path).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT session_id, message_id FROM fluxer_session_message").fetchall() == [
            (rows.session_id, rows.session_message_id)]
