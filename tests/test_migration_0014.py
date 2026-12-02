# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core 14: the poll message id and the ballot DM ids leave the core polls and poll_ballots tables. Every poll row, every
ballot and every row that points at a poll survives the rebuild, and the poll and ballot ids are kept. A file that still
needs the fluxer set's copy is refused before anything is written."""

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

POLL_COLUMNS = ("id, card_id, guild_id, channel_id, starter_id, kind, parent_poll_id, state, created_at, closes_at, "
                "closed_at, ballot_size, pending_ballot_size, sorted_at, outcome, winner_option_id, session_id, "
                "scope_sub_id")
BALLOT_COLUMNS = "poll_id, user_id, dm_failed, answered, reminded, via_sub_id"


def _migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_at(path, monkeypatch, core=14, extra={"fluxer": 3}).close()


def _rows(path: Path, sql: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute(sql).fetchall()


def test_the_poll_and_dm_columns_leave_the_core_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        poll_columns = {row[1] for row in c.execute("PRAGMA table_info(polls)")}
        ballot_columns = {row[1] for row in c.execute("PRAGMA table_info(poll_ballots)")}
        poll_indexes = {row[1] for row in c.execute("PRAGMA index_list(polls)")}
        ballot_indexes = {row[1] for row in c.execute("PRAGMA index_list(poll_ballots)")}
        assert c.execute("PRAGMA user_version").fetchone() == (14,)
    assert "message_id" not in poll_columns
    assert {"dm_channel_id", "dm_message_id"}.isdisjoint(ballot_columns)
    assert "polls_message" not in poll_indexes
    assert {"polls_open_once", "polls_state_closes", "polls_parent", "polls_scope"} <= poll_indexes
    assert "poll_ballots_user" in ballot_indexes


def test_the_poll_and_ballot_ids_survive_and_the_bindings_hold_the_messages(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    assert _rows(path, "SELECT id FROM polls") == [(rows.poll_id,)]
    assert _rows(path, "SELECT poll_id, user_id FROM poll_ballots") == [(rows.poll_id, "1002")]
    assert _rows(path, "SELECT poll_id, message_id FROM fluxer_poll_message") == [(rows.poll_id,
                                                                                   rows.poll_message_id)]
    assert _rows(path, "SELECT poll_id, user_id, dm_message_id FROM fluxer_ballot_message") == [
        (rows.poll_id, "1002", rows.ballot_message_id)]


def test_every_other_poll_column_and_ballot_column_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    before = (_rows(path, f"SELECT {POLL_COLUMNS} FROM polls ORDER BY id"),
              _rows(path, f"SELECT {BALLOT_COLUMNS} FROM poll_ballots ORDER BY poll_id, user_id"),
              _rows(path, "SELECT id, poll_id, position, starts_at, origin FROM poll_options ORDER BY id"),
              _rows(path, "SELECT poll_id, user_id, option_id, rank FROM poll_votes ORDER BY poll_id, user_id"))
    assert before[0] and before[1] and before[2] and before[3]

    _migrate(path, monkeypatch)

    after = (_rows(path, f"SELECT {POLL_COLUMNS} FROM polls ORDER BY id"),
             _rows(path, f"SELECT {BALLOT_COLUMNS} FROM poll_ballots ORDER BY poll_id, user_id"),
             _rows(path, "SELECT id, poll_id, position, starts_at, origin FROM poll_options ORDER BY id"),
             _rows(path, "SELECT poll_id, user_id, option_id, rank FROM poll_votes ORDER BY poll_id, user_id"))
    assert after == before


def test_the_rows_that_point_at_a_poll_still_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        # A closed poll with its winner and session, and a mirror of it: both are references that must survive.
        c.execute("UPDATE polls SET state = 'closed', closed_at = 1, outcome = 'winner', winner_option_id = 1, session_id = ? "
                  "WHERE id = ?", (rows.session_id, rows.poll_id))
        c.execute("INSERT INTO mirror_message (id, sub_id, channel_id, message_id, poll_id) "
                  "VALUES (2, 2, '3004', '5011', 1)")
        c.commit()

    _migrate(path, monkeypatch)

    assert _rows(path, "SELECT session_id FROM polls WHERE id = 1") == [(rows.session_id,)]
    assert _rows(path, "SELECT poll_id FROM mirror_message WHERE poll_id = 1") == [(1,)]
    assert _rows(path, "PRAGMA foreign_key_check") == []


def test_a_file_opened_without_the_fluxer_set_is_refused_and_untouched(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch,
                                                                       caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=13, extra={"fluxer": 3}).close()
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.glob("*.pre-v*")))

    # Core 12 and 13 already need the fluxer set, and the fluxer rows are a component this open does not know, so the
    # file is refused before anything is written.
    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseRefused) as info:
        Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.glob("*.pre-v*"))) == before


def test_a_v10_file_migrates_through_open_database_to_the_latest_schema(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    open_database(path).close()

    assert _rows(path, "SELECT poll_id, message_id FROM fluxer_poll_message") == [(rows.poll_id, rows.poll_message_id)]
    assert _rows(path, "PRAGMA user_version") == [(14,)]
