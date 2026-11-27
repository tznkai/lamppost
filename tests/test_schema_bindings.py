# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The latest schema, as the composition root opens it: no core table keeps a Fluxer message id or hash, except the
tables that a later phase still moves. Each later phase removes its tables from PENDING, and an empty PENDING is the
goal. This file opens at the latest version on purpose: its job is to describe the current schema, so it is exempt
from the pinning rule that migration tests follow."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from pathlib import Path

from tests.dbutil import open_test_db

# A column is forbidden when its name is one of these or ends in one of them, so `dm_message_id` and `via_message_id`
# count as a message id, and `via_message_id` is what a reaction records (a reaction's message is still a Fluxer id).
FORBIDDEN = re.compile(r"(^|_)(message_id|rendered_hash|content_hash)$")

# Tables that still hold a forbidden column until their phase moves them to the fluxer_* binding tables.
PENDING = frozenset({
    "sessions", "polls", "poll_ballots", "play_now", "mirror_message", "rsvp_reaction", "wake_request_dm",
})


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


def test_only_the_pending_tables_keep_a_fluxer_message_column(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    open_test_db(path).close()

    found = _forbidden_by_table(path)

    assert set(found) - PENDING == set(), "a table outside PENDING keeps a Fluxer message column"
    assert set(found) == set(PENDING), "PENDING names a table that no longer keeps one: remove it"


def test_no_core_table_holds_a_card_copy_or_board_message_column(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    open_test_db(path).close()

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert {row[1] for row in c.execute("PRAGMA table_info(cards)")}.isdisjoint({"channel_id", "message_id"})
        assert {row[1] for row in c.execute("PRAGMA table_info(card_subscription)")}.isdisjoint(
            {"message_id", "content_hash"})
        assert "rendered_hash" not in {row[1] for row in c.execute("PRAGMA table_info(card_runtime)")}
        assert "board" not in {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
