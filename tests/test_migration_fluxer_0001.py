# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fluxer component's first migration: the card, copy and board message ids move out of the core tables."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from tests.migration_util import open_at
from tests.v10_fixture import ADMIN, COPY_CHANNEL, COPY_GUILD, GAMES_CHANNEL, HASH, V10Rows, seed_v10


def test_v10_message_ids_move_to_the_fluxer_binding_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)

    open_at(path, monkeypatch, core=11, extra={"fluxer": 1}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT card_id, channel_id, message_id, rendered_hash FROM fluxer_card_message"
                         ).fetchall() == [(rows.card_id, GAMES_CHANNEL, rows.card_message_id, HASH)]
        assert c.execute("SELECT sub_id, message_id, content_hash FROM fluxer_copy_message").fetchall() == [
            (rows.sub_id, rows.copy_message_id, HASH)]
        assert c.execute("SELECT id, channel_id, message_id, content_hash FROM fluxer_board_message"
                         ).fetchall() == [(1, GAMES_CHANNEL, rows.board_message_id, HASH)]
        assert c.execute("SELECT channel_id FROM card_subscription WHERE id = ?", (rows.sub_id,)).fetchone() == (
            COPY_CHANNEL,)
        versions = dict(c.execute("SELECT component, version FROM schema_versions").fetchall())
    assert versions == {"core": 11, "fluxer": 1}


def test_fluxer_tables_reject_a_message_id_that_is_not_a_snowflake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                                   ) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=11, extra={"fluxer": 1}).close()

    with contextlib.closing(sqlite3.connect(path)) as c, pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO fluxer_card_message (card_id, channel_id, message_id) VALUES (2, '3001', '12a')")


def _v11_with_unusual_v1_rows(path: Path, monkeypatch: pytest.MonkeyPatch) -> V10Rows:
    """A schema-11 file (no fluxer set yet) with v1-era message rows the fluxer copy must cope with: a card that has a
    message but no channel, two cards sharing one message id, and a second copy sharing the first copy's message id."""
    rows = seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=11).close()
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("INSERT INTO cards (id, title, created_by, created_at, updated_at, state, message_id) "
                  "VALUES (3, 'No Channel', ?, 1, 1, 'draft', '5003')", (ADMIN,))
        c.execute("INSERT INTO cards (id, title, created_by, created_at, updated_at, state, channel_id, message_id) "
                  "VALUES (4, 'Shared Message', ?, 1, 1, 'draft', ?, '5004')", (ADMIN, GAMES_CHANNEL))
        c.execute("INSERT INTO cards (id, title, created_by, created_at, updated_at, state, channel_id, message_id) "
                  "VALUES (5, 'Shared Message Too', ?, 1, 1, 'draft', ?, '5004')", (ADMIN, GAMES_CHANNEL))
        c.execute("INSERT INTO card_subscription (card_id, guild_id, channel_id, message_id, content_hash, paused) "
                  "VALUES (1, ?, '3009', ?, ?, 0)", (COPY_GUILD, rows.copy_message_id, HASH))
        c.commit()
    return rows


def test_fluxer_card_rows_without_a_channel_are_skipped_and_a_shared_message_keeps_the_lowest_card(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = _v11_with_unusual_v1_rows(path, monkeypatch)

    open_at(path, monkeypatch, core=11, extra={"fluxer": 1}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT card_id, channel_id, message_id FROM fluxer_card_message ORDER BY card_id"
                         ).fetchall() == [(rows.card_id, GAMES_CHANNEL, rows.card_message_id),
                                          (4, GAMES_CHANNEL, "5004")]


def test_fluxer_copy_rows_sharing_a_message_keep_the_lowest_subscription(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = _v11_with_unusual_v1_rows(path, monkeypatch)

    open_at(path, monkeypatch, core=11, extra={"fluxer": 1}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT sub_id, message_id, content_hash FROM fluxer_copy_message").fetchall() == [
            (rows.sub_id, rows.copy_message_id, HASH)]
        assert c.execute("SELECT COUNT(*) FROM card_subscription WHERE channel_id = '3009'").fetchone() == (1,)
