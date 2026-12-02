# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core 12: the card, copy and board message ids leave the core tables, and every other row survives the rebuilds."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from pathlib import Path

import pytest

import lamppost.store.db as dbmod
from lamppost.logs import FIELDS_ATTR
from lamppost.store.db import Database, DatabaseRefused
from tests.migration_util import open_at
from tests.v10_fixture import COPY_CHANNEL, seed_v10

# The columns that stay, per rebuilt table. Every other table is compared in full.
KEPT = {
    "cards": "id, title, description, created_by, approved_by, created_at, updated_at, slug, how_to_join, first_time, "
             "sort_order, show_details, state",
    "card_subscription": "id, card_id, guild_id, channel_id, paused, mode, local_channel_id",
    "card_runtime": "card_id, probe_failing_since, probe_alert_sent",
}
FLUXER = ("fluxer_card_message", "fluxer_copy_message", "fluxer_board_message")


def _snapshot(path: Path) -> dict[str, list[tuple]]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        names = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        return {name: c.execute(f"SELECT {KEPT.get(name, '*')} FROM {name} ORDER BY rowid").fetchall()
                for name in names if name not in FLUXER and name != "schema_versions"}


def _columns(path: Path, table: str) -> set[str]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return {row[1] for row in c.execute(f"PRAGMA table_info({table})")}


def _migrate(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_at(path, monkeypatch, core=12, extra={"fluxer": 1}).close()


def test_the_message_columns_leave_the_core_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    assert {"channel_id", "message_id"}.isdisjoint(_columns(path, "cards"))
    assert {"message_id", "content_hash"}.isdisjoint(_columns(path, "card_subscription"))
    assert "rendered_hash" not in _columns(path, "card_runtime")
    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'board'").fetchone() == (0,)
        assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' AND name IN "
                         "('cards_message', 'card_subscription_message')").fetchone() == (0,)
        assert c.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'cards_slug'").fetchone()


def test_every_other_row_survives_the_rebuilds_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    before = _snapshot(path)

    _migrate(path, monkeypatch)

    after = _snapshot(path)
    assert set(after) == set(before) - {"board"}
    assert after == {name: rows for name, rows in before.items() if name != "board"}
    assert before["card_subscription"][0][:4] == (1, 1, "4002", COPY_CHANNEL)


def test_the_fluxer_binding_tables_keep_the_seeded_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT message_id FROM fluxer_card_message").fetchall() == [(rows.card_message_id,)]
        assert c.execute("SELECT message_id FROM fluxer_copy_message").fetchall() == [(rows.copy_message_id,)]
        assert c.execute("SELECT message_id FROM fluxer_board_message").fetchall() == [(rows.board_message_id,)]


def test_the_rebuilt_database_has_no_dangling_references_and_keeps_its_backup(tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA user_version").fetchone() == (12,)
    assert path.with_name("panel.db.pre-v11").exists()


def test_a_deleted_highest_subscription_id_is_not_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("DELETE FROM card_subscription WHERE id = 2")    # the both copy: the highest id
        c.commit()

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        new_id = c.execute("INSERT INTO card_subscription (card_id, guild_id, channel_id) "
                           "VALUES (1, '4004', '3009')").lastrowid
        c.commit()
    assert new_id is not None and new_id > 2


def test_subscription_ids_are_not_reused_when_no_subscription_is_left(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("DELETE FROM card_subscription")                  # the table is empty; its sequence is not
        c.commit()

    _migrate(path, monkeypatch)

    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        new_id = c.execute("INSERT INTO card_subscription (card_id, guild_id, channel_id) "
                           "VALUES (1, '4004', '3009')").lastrowid
        c.commit()
    assert new_id is not None and new_id > 2


# Core 12 drops the message ids only after the fluxer set has copied them. An open with no extra sets must never
# run it over a file that holds data, so the runner refuses it before any backup or write.

def test_a_v10_file_opened_without_extra_sets_is_refused_and_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                       caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir()))

    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseRefused) as info:
        Database.open(path, ())

    assert info.value.reason == "unavailable"
    orders = [getattr(r, FIELDS_ATTR) for r in caplog.records if r.getMessage() == "db_migration_order"]
    assert orders == [{"kind": "core", "code": 12}]
    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in tmp_path.iterdir())) == before
    assert list(tmp_path.glob("*.pre-v*")) == []


def test_the_same_v10_file_migrates_through_open_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    open_at(path, monkeypatch, core=13, extra={"fluxer": 2}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone() == (13,)
        assert c.execute("SELECT message_id FROM fluxer_card_message").fetchall() == [(rows.card_message_id,)]
        assert c.execute("SELECT message_id FROM fluxer_copy_message").fetchall() == [(rows.copy_message_id,)]
        assert c.execute("SELECT message_id FROM fluxer_board_message").fetchall() == [(rows.board_message_id,)]


def test_a_fresh_database_opened_without_extra_sets_reaches_the_latest_core(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"

    Database.open(path, ()).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone() == (dbmod.LATEST_VERSION,)


def test_a_file_at_core_12_opened_without_extra_sets_is_not_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Pinned to 12, so core 13 (which needs the fluxer set) is not pending. Nothing is pending at 0012 here, so the
    # open is not refused. The file has no fluxer row, because no fluxer set was ever applied.
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=12).close()

    open_at(path, monkeypatch, core=12).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone() == (12,)
