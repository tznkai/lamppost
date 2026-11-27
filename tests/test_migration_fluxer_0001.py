# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fluxer component's first migration: the card, copy and board message ids move out of the core tables."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from tests.migration_util import open_at
from tests.v10_fixture import COPY_CHANNEL, GAMES_CHANNEL, HASH, seed_v10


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
