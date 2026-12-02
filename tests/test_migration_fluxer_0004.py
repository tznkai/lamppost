# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fluxer component's fourth migration: the play-now message, every mirror, the RSVP origin, the wake DM and the
degraded channels move into fluxer_* binding tables. Each usable row is copied with its key, and the origin rows are
the presence rows that carry a via_message_id. Deleting a session cascades its origin rows away."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from tests.migration_util import open_at
from tests.v10_fixture import seed_v10

PLAY_NOW_MESSAGE_ID_SQL = "SELECT play_now_id, message_id FROM fluxer_play_now_message"
ORIGIN_SQL = "SELECT session_id, user_id, choice, via_message_id FROM fluxer_rsvp_origin"


def _at_core_14_without_fluxer_4(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A v10 fixture migrated to core 14 with the fluxer set at 3, plus the rows the fixture does not hold: a poll
    mirror and a play-now mirror in the both copy, and an RSVP whose origin is the both copy's mirror."""
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=14, extra={"fluxer": 3}).close()
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("INSERT INTO mirror_message (sub_id, channel_id, message_id, poll_id) "
                  "VALUES (2, '3003', '5010', 1)")
        c.execute("INSERT INTO mirror_message (sub_id, channel_id, message_id, play_now_id) "
                  "VALUES (2, '3003', '5011', 1)")
        c.execute("UPDATE rsvp_reaction SET via_sub_id = 2, via_message_id = '5007' WHERE session_id = 1 "
                  "AND user_id = '1002'")
        c.commit()


def _rows(path: Path, sql: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute(sql).fetchall()


def _migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_at(path, monkeypatch, core=14, extra={"fluxer": 4}).close()


def test_each_remaining_message_id_is_copied_to_its_binding_table(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_without_fluxer_4(path, monkeypatch)

    _migrate(path, monkeypatch)

    assert _rows(path, PLAY_NOW_MESSAGE_ID_SQL) == [(1, "5008")]
    assert _rows(path, ORIGIN_SQL) == [(1, "1002", "going", "5007")]
    assert _rows(path, "SELECT card_id, admin_id, kind, channel_id, message_id, opened_at FROM fluxer_wake_dm") == [
        (1, "1001", "request", "3006", "5009", 1)]
    assert _rows(path, "SELECT channel_id, alerted_at, last_retry_at FROM fluxer_reaction_degraded") == [
        ("3002", 1, 1)]


def test_every_mirror_kind_is_copied_with_its_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_without_fluxer_4(path, monkeypatch)

    _migrate(path, monkeypatch)

    assert _rows(path, "SELECT id, sub_id, channel_id, message_id, session_id, poll_id, play_now_id "
                       "FROM fluxer_mirror_message ORDER BY id") == [
        (1, 2, "3003", "5007", 1, None, None),
        (2, 2, "3003", "5010", None, 1, None),
        (3, 2, "3003", "5011", None, None, 1),
    ]


def test_the_origin_key_references_the_presence_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_without_fluxer_4(path, monkeypatch)

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        fks = c.execute("PRAGMA foreign_key_list(fluxer_rsvp_origin)").fetchall()
        assert c.execute("PRAGMA user_version").fetchone() == (14,)
    assert len(fks) == 3
    assert {row[2] for row in fks} == {"rsvp_reaction"}
    assert {(row[3], row[4]) for row in fks} == {("session_id", "session_id"), ("user_id", "user_id"),
                                                  ("choice", "choice")}


def test_a_presence_row_without_an_origin_gets_no_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_without_fluxer_4(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("INSERT INTO rsvp_reaction (session_id, user_id, choice, added_at, seq, implicit) "
                  "VALUES (1, '1003', 'maybe', 2, 2, 0)")
        c.commit()

    _migrate(path, monkeypatch)

    assert [row[:2] for row in _rows(path, ORIGIN_SQL)] == [(1, "1002")]


def test_the_session_cascade_removes_its_origin_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_without_fluxer_4(path, monkeypatch)
    _migrate(path, monkeypatch)
    assert _rows(path, ORIGIN_SQL) == [(1, "1002", "going", "5007")]

    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("DELETE FROM sessions WHERE id = 1")
        c.commit()
    assert _rows(path, ORIGIN_SQL) == []


def test_the_migration_leaves_no_dangling_reference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_14_without_fluxer_4(path, monkeypatch)

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        versions = dict(c.execute("SELECT component, version FROM schema_versions").fetchall())
    assert versions == {"core": 14, "fluxer": 4}
