# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core 15: the play-now message id, the mirror, wake DM and degraded-channel tables and the RSVP origin's message id
leave the core. play_now and rsvp_reaction are rebuilt, and rsvp_reaction becomes rsvp_presence. Every row, every id
and every other column survives, and the fluxer origin's foreign key follows the rename."""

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

PLAY_NOW_COLUMNS = ("id, card_id, guild_id, channel_id, presser_id, offers_wake, state, created_at, expires_at, "
                    "scope_sub_id")
PRESENCE_COLUMNS = "session_id, user_id, choice, added_at, seq, implicit, via_sub_id"


def _migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_at(path, monkeypatch, core=15, extra={"fluxer": 4}).close()


def _rows(path: Path, sql: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute(sql).fetchall()


def _names(path: Path, kind: str) -> set[str]:
    return {row[0] for row in _rows(path, f"SELECT name FROM sqlite_master WHERE type = '{kind}'")}


def _at_core_14_with_every_kind_of_mirror(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A v10 fixture at core 14 and fluxer 4. The fixture holds a session, poll and play-now mirror and an RSVP origin,
    so every message id the core tables still held is in the fluxer tables."""
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=14, extra={"fluxer": 4}).close()


def test_the_message_columns_and_tables_leave_the_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    play_now_columns = {row[1] for row in _rows(path, "PRAGMA table_info(play_now)")}
    tables = _names(path, "table")
    indexes = _names(path, "index")
    assert "message_id" not in play_now_columns
    assert {"rsvp_reaction", "mirror_message", "wake_request_dm", "reaction_degraded"}.isdisjoint(tables)
    assert "rsvp_presence" in tables
    assert {"rsvp_presence_seq", "play_now_card", "play_now_scope"} <= indexes
    assert "rsvp_reaction_seq" not in indexes
    assert _rows(path, "PRAGMA user_version") == [(15,)]


def test_the_presence_rows_and_the_play_now_rows_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_with_every_kind_of_mirror(path, monkeypatch)
    before = (_rows(path, f"SELECT {PLAY_NOW_COLUMNS} FROM play_now ORDER BY id"),
              _rows(path, f"SELECT {PRESENCE_COLUMNS} FROM rsvp_reaction ORDER BY session_id, user_id, choice"))
    assert before[0] and before[1]

    _migrate(path, monkeypatch)

    after = (_rows(path, f"SELECT {PLAY_NOW_COLUMNS} FROM play_now ORDER BY id"),
             _rows(path, f"SELECT {PRESENCE_COLUMNS} FROM rsvp_presence ORDER BY session_id, user_id, choice"))
    assert after == before


def test_the_origin_foreign_key_reads_rsvp_presence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_with_every_kind_of_mirror(path, monkeypatch)

    _migrate(path, monkeypatch)

    fks = _rows(path, "PRAGMA foreign_key_list(fluxer_rsvp_origin)")
    assert {row[2] for row in fks} == {"rsvp_presence"}
    assert _rows(path, "PRAGMA foreign_key_check") == []


def test_the_origin_rows_still_point_at_their_presence_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=14, extra={"fluxer": 4}).close()
    before = _rows(path, "SELECT session_id, user_id, choice, via_message_id FROM fluxer_rsvp_origin")
    assert before == [(1, "1002", "going", "5007")]

    _migrate(path, monkeypatch)

    assert _rows(path, "SELECT session_id, user_id, choice, via_message_id FROM fluxer_rsvp_origin") == before
    assert _rows(path, "SELECT session_id, user_id, choice FROM rsvp_presence "
                       "JOIN fluxer_rsvp_origin USING (session_id, user_id, choice)") == [(1, "1002", "going")]


def test_a_session_cascade_removes_its_presence_and_origin_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_with_every_kind_of_mirror(path, monkeypatch)
    _migrate(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("DELETE FROM sessions WHERE id = 1")
        c.commit()

    assert _rows(path, "SELECT COUNT(*) FROM rsvp_presence") == [(0,)]
    assert _rows(path, "SELECT COUNT(*) FROM fluxer_rsvp_origin") == [(0,)]


def test_a_play_now_delete_removes_its_binding_and_its_mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_with_every_kind_of_mirror(path, monkeypatch)
    _migrate(path, monkeypatch)
    assert _rows(path, "SELECT play_now_id, message_id FROM fluxer_play_now_message") == [(1, "5008")]

    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("DELETE FROM play_now WHERE id = 1")
        c.commit()

    assert _rows(path, "SELECT COUNT(*) FROM fluxer_play_now_message") == [(0,)]
    assert _rows(path, "SELECT COUNT(*) FROM fluxer_mirror_message WHERE play_now_id = 1") == [(0,)]


def test_a_file_at_core_14_is_refused_without_the_fluxer_set_and_left_untouched(tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch,
                                                                              caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_with_every_kind_of_mirror(path, monkeypatch)
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.glob("*.pre-v*")))

    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseRefused):
        Database.open(path, ())

    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.glob("*.pre-v*"))) == before


def test_a_v10_file_migrates_through_open_database_to_the_latest_schema(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    open_database(path).close()

    assert _rows(path, "SELECT poll_id, message_id FROM fluxer_poll_message") == [(rows.poll_id, rows.poll_message_id)]
    assert _rows(path, "SELECT play_now_id, message_id FROM fluxer_play_now_message") == [(1, rows.play_now_message_id)]
    assert _rows(path, "PRAGMA user_version") == [(15,)]
