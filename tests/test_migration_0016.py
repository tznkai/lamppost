# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core 16: the player statistics tables. A database at core 15 with data in every table gains the six stats tables
and keeps every seeded row. Each CHECK rejects a bad row."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from lamppost.app import open_database
from tests.migration_util import open_at
from tests.v10_fixture import seed_v10

STAT_TABLES = {"stat_sample", "stat_bucket", "stat_sweep", "stat_grid", "stat_report", "stat_adoption"}
SEEDED_QUERIES = (
    "SELECT id, title, state FROM cards ORDER BY id",
    "SELECT id, card_id, guild_id, channel_id, presser_id, state FROM play_now ORDER BY id",
    "SELECT play_now_id, message_id FROM fluxer_play_now_message ORDER BY play_now_id",
    "SELECT session_id, user_id, choice, seq FROM rsvp_presence ORDER BY session_id, user_id, choice",
    "SELECT poll_id, message_id FROM fluxer_poll_message ORDER BY poll_id",
    "SELECT card_id, channel_id, message_id FROM fluxer_card_message ORDER BY card_id",
)


def _rows(path: Path, sql: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute(sql).fetchall()


def _at_core_15_with_data(path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """A v10 fixture moved to core 15 and fluxer 4: the prior version, holding a row in every table. Returns the seeded
    card id."""
    rows = seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=15, extra={"fluxer": 4}).close()
    return rows.card_id


def _migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_at(path, monkeypatch, core=16, extra={"fluxer": 4}).close()


def _insert(path: Path, sql: str, params: tuple = ()) -> None:
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute(sql, params)
        c.commit()


def test_the_stats_tables_and_the_empty_sweep_marker_are_created(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_15_with_data(path, monkeypatch)

    _migrate(path, monkeypatch)

    tables = {row[0] for row in _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    indexes = {row[0] for row in _rows(path, "SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert STAT_TABLES <= tables
    assert {"stat_sample_server_ts", "stat_sample_ts", "stat_bucket_start"} <= indexes
    assert _rows(path, "SELECT id, watermark_ts FROM stat_sweep") == [(1, None)]
    assert _rows(path, "PRAGMA user_version") == [(16,)]


def test_the_seeded_rows_survive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_15_with_data(path, monkeypatch)
    before = [_rows(path, sql) for sql in SEEDED_QUERIES]
    assert all(before), "the seed must hold a row in each table under test"

    _migrate(path, monkeypatch)

    assert [_rows(path, sql) for sql in SEEDED_QUERIES] == before


def test_a_fresh_file_opens_at_the_latest_schema_with_the_stats_tables(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"

    open_database(path).close()

    assert STAT_TABLES <= {row[0] for row in _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert _rows(path, "PRAGMA user_version") == [(16,)]


def test_a_sample_with_up_and_no_online_count_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    card_id = _at_core_15_with_data(path, monkeypatch)
    _migrate(path, monkeypatch)

    with pytest.raises(sqlite3.IntegrityError):
        _insert(path, "INSERT INTO stat_sample (server_id, ts, state, online, max) VALUES (?, 1000, 'up', NULL, 8)",
                (card_id,))


def test_an_off_sample_with_three_players_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    card_id = _at_core_15_with_data(path, monkeypatch)
    _migrate(path, monkeypatch)

    with pytest.raises(sqlite3.IntegrityError):
        _insert(path, "INSERT INTO stat_sample (server_id, ts, state, online, max) VALUES (?, 1000, 'off', 3, NULL)",
                (card_id,))


def test_a_bucket_start_that_is_not_a_quarter_hour_is_rejected(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    card_id = _at_core_15_with_data(path, monkeypatch)
    _migrate(path, monkeypatch)

    with pytest.raises(sqlite3.IntegrityError):
        _insert(path, "INSERT INTO stat_bucket (server_id, start_ts, min, max, mean, median, observed_s, capacity) "
                      "VALUES (?, 901, 0, 0, 0, 0, 900, NULL)", (card_id,))


def test_a_grid_slot_of_96_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    card_id = _at_core_15_with_data(path, monkeypatch)
    _migrate(path, monkeypatch)

    with pytest.raises(sqlite3.IntegrityError):
        _insert(path, "INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, 0, 96, 1, 1)", (card_id,))
