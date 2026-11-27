# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fluxer component's second migration: a session's message id moves out of the core sessions table, and the copy
keeps only usable ids, each once."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from tests.migration_util import open_at
from tests.v10_fixture import FAR_FUTURE, GAMES_CHANNEL, V10Rows, seed_v10


def _at_core_12(path: Path, monkeypatch: pytest.MonkeyPatch) -> V10Rows:
    """A v10 fixture migrated to core 12 with the fluxer set at 1, so fluxer 0002 is the next pending migration."""
    rows = seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=12, extra={"fluxer": 1}).close()
    return rows


def _add_session(path: Path, session_id: int, message_id: str) -> None:
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("INSERT INTO sessions (id, card_id, guild_id, channel_id, message_id, starts_at, ends_at, proposer_id, "
                  "state, created_at) VALUES (?, 1, '4001', ?, ?, ?, ?, '1001', 'upcoming', 1)",
                  (session_id, GAMES_CHANNEL, message_id, FAR_FUTURE, FAR_FUTURE + 3600))
        c.commit()


def test_the_seeded_session_message_id_is_copied_to_the_binding_table(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = _at_core_12(path, monkeypatch)

    open_at(path, monkeypatch, core=12, extra={"fluxer": 2}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT session_id, message_id FROM fluxer_session_message").fetchall() == [
            (rows.session_id, rows.session_message_id)]
        versions = dict(c.execute("SELECT component, version FROM schema_versions").fetchall())
    assert versions == {"core": 12, "fluxer": 2}


def test_a_session_with_the_placeholder_id_is_skipped_and_the_copy_still_runs(tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = _at_core_12(path, monkeypatch)
    _add_session(path, 2, "0")

    open_at(path, monkeypatch, core=12, extra={"fluxer": 2}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT session_id, message_id FROM fluxer_session_message ORDER BY session_id").fetchall() == [
            (rows.session_id, rows.session_message_id)]


def test_a_message_id_shared_by_several_sessions_is_copied_once_from_the_lowest_session(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows = _at_core_12(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("DROP INDEX sessions_message")         # the unique index would refuse the repeat; old data may lack it
        c.commit()
    _add_session(path, 3, rows.session_message_id)
    _add_session(path, 2, rows.session_message_id)

    open_at(path, monkeypatch, core=12, extra={"fluxer": 2}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT session_id, message_id FROM fluxer_session_message").fetchall() == [
            (rows.session_id, rows.session_message_id)]
