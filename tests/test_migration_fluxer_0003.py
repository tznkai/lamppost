# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fluxer component's third migration: a poll's message id and each ballot's DM ids move out of the core polls and
poll_ballots tables. The copy keeps every usable id, and a DM message id that several ballots share is kept for each ballot."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from tests.migration_util import open_at
from tests.v10_fixture import seed_v10


def _at_core_13_without_fluxer_3(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A v10 fixture migrated to core 13 with the fluxer set at 2, so fluxer 0003 is the next pending migration."""
    seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=13, extra={"fluxer": 2}).close()


def test_the_seeded_poll_and_ballot_ids_are_copied_to_the_binding_tables(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_13_without_fluxer_3(path, monkeypatch)

    open_at(path, monkeypatch, core=13, extra={"fluxer": 3}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT poll_id, message_id FROM fluxer_poll_message").fetchall() == [(1, "5005")]
        assert c.execute("SELECT poll_id, user_id, dm_channel_id, dm_message_id FROM fluxer_ballot_message"
                         ).fetchall() == [(1, "1002", "3006", "5006")]
        versions = dict(c.execute("SELECT component, version FROM schema_versions").fetchall())
    assert versions == {"core": 13, "fluxer": 3}


def test_a_ballot_with_no_dm_sent_gets_no_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_13_without_fluxer_3(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("INSERT INTO poll_ballots (poll_id, user_id, dm_failed) VALUES (1, '1003', 1)")
        c.commit()

    open_at(path, monkeypatch, core=13, extra={"fluxer": 3}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT COUNT(*) FROM fluxer_ballot_message WHERE user_id = '1003'").fetchone() == (0,)


def test_a_dm_message_shared_by_several_ballots_keeps_a_binding_for_each_ballot(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_13_without_fluxer_3(path, monkeypatch)
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("INSERT INTO poll_ballots (poll_id, user_id, dm_channel_id, dm_message_id) "
                  "VALUES (1, '1003', '3006', '5006')")
        c.commit()

    open_at(path, monkeypatch, core=13, extra={"fluxer": 3}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT poll_id, user_id, dm_channel_id, dm_message_id FROM fluxer_ballot_message "
                         "ORDER BY user_id").fetchall() == [
            (1, "1002", "3006", "5006"), (1, "1003", "3006", "5006")]


def test_deleting_a_ballot_deletes_its_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_core_13_without_fluxer_3(path, monkeypatch)
    open_at(path, monkeypatch, core=13, extra={"fluxer": 3}).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("DELETE FROM poll_ballots WHERE poll_id = 1 AND user_id = '1002'")
        assert c.execute("SELECT COUNT(*) FROM fluxer_ballot_message").fetchone() == (0,)
