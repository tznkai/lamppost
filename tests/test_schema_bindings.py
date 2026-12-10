# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The latest schema, as the composition root opens it: no core table keeps a Fluxer message id, a rendered hash or a
content hash. The Fluxer message ids live in the `fluxer_*` binding tables, and `seed_v10` puts one seeded id in each.
This file opens at the latest version on purpose: its job is to describe the current schema, so it is exempt from the
pinning rule that migration tests follow."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from pathlib import Path

import pytest

from tests.dbutil import open_test_db
from tests.v10_fixture import seed_v10

# A column is forbidden when its name is one of these or ends in one of them, so `dm_message_id` and `via_message_id`
# count as a message id. A reaction's origin is a Fluxer message, so it is forbidden in a core table too.
FORBIDDEN = re.compile(r"(^|_)(message_id|rendered_hash|content_hash)$")

# Tables that still hold a forbidden column. Every one has moved, so this set is empty.
PENDING: frozenset[str] = frozenset()


def _forbidden_by_table(path: Path) -> dict[str, set[str]]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        tables = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT LIKE 'fluxer_%'")]
        found: dict[str, set[str]] = {}
        for table in tables:
            columns = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
            hits = {col for col in columns if FORBIDDEN.search(col)}
            if hits:
                found[table] = hits
        return found


def _rows(path: Path, sql: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute(sql).fetchall()


def test_no_core_table_keeps_a_fluxer_message_column(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    open_test_db(path).close()

    found = _forbidden_by_table(path)

    assert found == {}, "a core table keeps a Fluxer message, hash or origin column"
    assert set(found) == set(PENDING)


def test_no_core_table_is_named_for_a_chat_message_or_reaction(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    open_test_db(path).close()

    tables = {row[0] for row in _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'")}

    assert {"mirror_message", "wake_request_dm", "reaction_degraded", "rsvp_reaction"}.isdisjoint(tables)
    assert "rsvp_presence" in tables


def test_no_core_table_holds_a_card_copy_or_board_message_column(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    open_test_db(path).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert {row[1] for row in c.execute("PRAGMA table_info(cards)")}.isdisjoint({"channel_id", "message_id"})
        assert {row[1] for row in c.execute("PRAGMA table_info(card_subscription)")}.isdisjoint(
            {"message_id", "content_hash"})
        assert "rendered_hash" not in {row[1] for row in c.execute("PRAGMA table_info(card_runtime)")}
        assert "board" not in {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


# The seeded id of each binding table, as seed_v10 writes it. The card, copy and board ids come from the earlier
# earlier builds' bindings, and the rest from this build's.
BINDINGS = {
    "card": ("SELECT card_id, message_id FROM fluxer_card_message", [(1, "5001")]),
    "copy": ("SELECT sub_id, message_id FROM fluxer_copy_message", [(1, "5002")]),
    "board": ("SELECT id, message_id FROM fluxer_board_message", [(1, "5003")]),
    "session": ("SELECT session_id, message_id FROM fluxer_session_message", [(1, "5004")]),
    "poll": ("SELECT poll_id, message_id FROM fluxer_poll_message", [(1, "5005")]),
    "ballot DM": ("SELECT poll_id, user_id, dm_message_id FROM fluxer_ballot_message", [(1, "1002", "5006")]),
    "play-now": ("SELECT play_now_id, message_id FROM fluxer_play_now_message", [(1, "5008")]),
    "mirror": ("SELECT id, message_id FROM fluxer_mirror_message ORDER BY id",
               [(1, "5007"), (2, "5010"), (3, "5011")]),
    "wake DM": ("SELECT card_id, admin_id, message_id FROM fluxer_wake_dm", [(1, "1001", "5009")]),
    "RSVP origin": ("SELECT session_id, user_id, via_message_id FROM fluxer_rsvp_origin", [(1, "1002", "5007")]),
}


def test_every_seeded_message_id_is_in_its_binding_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)

    open_test_db(path).close()

    for label, (sql, expected) in BINDINGS.items():
        assert _rows(path, sql) == expected, label


def test_no_other_table_holds_a_seeded_message_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    open_test_db(path).close()
    seeded = {row[-1] for _, rows in BINDINGS.values() for row in rows}

    with contextlib.closing(sqlite3.connect(path)) as c:
        tables = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT LIKE 'fluxer_%'")]
        for table in tables:
            for column in [row[1] for row in c.execute(f"PRAGMA table_info({table})")]:
                for (message,) in c.execute(f"SELECT CAST({column} AS TEXT) FROM {table}"):
                    assert message not in seeded, f"{table}.{column} holds a seeded message id"


def test_the_seeded_non_message_rows_are_kept_and_no_reference_dangles(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)

    open_test_db(path).close()

    assert _rows(path, "SELECT COUNT(*) FROM cards") == [(2,)]
    assert _rows(path, "SELECT id FROM sessions") == [(1,)]
    assert _rows(path, "SELECT id FROM polls") == [(1,)]
    assert _rows(path, "SELECT id FROM play_now") == [(1,)]
    assert _rows(path, "SELECT session_id, user_id, choice FROM rsvp_presence") == [(1, "1002", "going")]
    assert _rows(path, "SELECT channel_id FROM fluxer_reaction_degraded") == [("3002",)]
    assert _rows(path, "PRAGMA foreign_key_check") == []
