# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The startup cleanup of unbound upcoming sessions: a session stored but never shown (a crash between the store and the
bind, or a failed undo) has no home message, and nothing else can reach it. `bindings.clear_unbound_upcoming` deletes
those rows, and `__main__.clear_unbound_sessions` runs it once at startup and logs ids only."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import lamppost_fluxer.__main__ as panel_main
from lamppost.domain import cards, sessions
from lamppost.logs import FIELDS_ATTR
from lamppost.store.db import Database
from lamppost_fluxer import bindings
from tests.dbutil import open_test_db
from tests.session_util import shown_session

GUILD = "2001"
SESSION_CH = "3200"
PROPOSER = "6201"
ADMIN = "1001"
STARTS = 1_800_000_000
HOUR = 3600


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = open_test_db(tmp_path / "unbound.db")
    try:
        yield database
    finally:
        database.close()


def seed_card(conn: Any) -> int:
    card = cards.create_card(conn, slug="lobby", title="Lobby", author_id=ADMIN, now=1)
    cards.set_state(conn, card, "live", 1)
    return card


def store_unshown(conn: Any, card_id: int, starts: int, **fields: Any) -> int:
    """A session stored the way the store half of store-then-show does: no binding is written."""
    return sessions.add(conn, card_id=card_id, guild_id=GUILD, channel_id=SESSION_CH, starts_at=starts,
                        ends_at=starts + HOUR, proposer_id=PROPOSER, now=1, proposer_cap=False, **fields)


def store_shown(conn: Any, card_id: int, starts: int, message_id: str) -> int:
    return shown_session(conn, message_id=message_id, card_id=card_id, guild_id=GUILD, channel_id=SESSION_CH,
                         starts_at=starts, ends_at=starts + HOUR, proposer_id=PROPOSER, now=1)


async def test_an_unbound_upcoming_session_is_deleted_and_a_bound_one_is_kept(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        card = seed_card(conn)
        return store_unshown(conn, card, STARTS), store_shown(conn, card, STARTS + 2 * HOUR, "7001")

    unbound, bound = await db.run(seed)
    cleared = await db.run(bindings.clear_unbound_upcoming)

    assert cleared.removed == [unbound]
    assert await db.run(lambda c: sessions.get(c, unbound)) is None
    kept = await db.run(lambda c: sessions.get(c, bound))
    assert kept is not None and kept.state == "upcoming"
    assert await db.run(lambda c: bindings.session_message(c, bound)) == "7001"


async def test_an_unbound_session_that_ended_or_was_cancelled_is_left_alone(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        card = seed_card(conn)
        ended = store_unshown(conn, card, STARTS)
        cancelled = store_unshown(conn, card, STARTS + 2 * HOUR)
        sessions.end_if(conn, ended, STARTS + HOUR)
        sessions.cancel_if(conn, cancelled, STARTS + HOUR)
        return ended, cancelled

    ended, cancelled = await db.run(seed)

    assert (await db.run(bindings.clear_unbound_upcoming)).removed == []
    assert (await db.run(lambda c: sessions.get(c, ended))).state == "ended"          # type: ignore[union-attr]
    assert (await db.run(lambda c: sessions.get(c, cancelled))).state == "cancelled"  # type: ignore[union-attr]


async def test_clearing_again_finds_nothing_to_delete(db: Database) -> None:
    await db.run(lambda c: store_unshown(c, seed_card(c), STARTS))

    assert len((await db.run(bindings.clear_unbound_upcoming)).removed) == 1
    assert (await db.run(bindings.clear_unbound_upcoming)).removed == []


async def test_the_startup_log_names_session_ids_and_never_a_user(db: Database,
                                                                   caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    unbound = await db.run(lambda c: store_unshown(c, seed_card(c), STARTS))

    await panel_main.clear_unbound_sessions(db)

    cleared = [getattr(r, FIELDS_ATTR, {}) for r in caplog.records if r.getMessage() == "session_unbound_cleared"]
    assert cleared == [{"session_id": unbound}]
    logged = repr([(r.getMessage(), getattr(r, FIELDS_ATTR, {})) for r in caplog.records])
    assert PROPOSER not in logged
    assert ADMIN not in logged


async def test_a_failed_cleanup_is_logged_and_startup_goes_on(db: Database, caplog: pytest.LogCaptureFixture,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.INFO)

    def broken(conn: Any) -> list[int]:
        raise RuntimeError("disk trouble")

    monkeypatch.setattr(bindings, "clear_unbound_upcoming", broken)

    await panel_main.clear_unbound_sessions(db)          # must not raise

    names = [r.getMessage() for r in caplog.records]
    assert "session_unbound_clear_failed" in names


async def test_a_cleared_weekly_occurrence_whose_predecessor_is_gone_logs_its_series_ended(
        db: Database, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)

    def seed(conn: Any) -> int:
        card = seed_card(conn)
        predecessor = store_unshown(conn, card, STARTS, recurrence="weekly")
        assert sessions.mark_next_posted_if(conn, predecessor)
        occurrence = store_unshown(conn, card, STARTS + 7 * 24 * HOUR, recurrence="weekly", series_id=predecessor)
        # Stand in for the retention purge, which deletes a closed predecessor that has posted its successor.
        conn.execute("DELETE FROM sessions WHERE id = ?", (predecessor,))
        return occurrence

    occurrence = await db.run(seed)

    await panel_main.clear_unbound_sessions(db)

    ended = [getattr(r, FIELDS_ATTR, {}) for r in caplog.records if r.getMessage() == "session_unbound_series_ended"]
    assert ended == [{"session_id": occurrence}]
    logged = repr([(r.getMessage(), getattr(r, FIELDS_ATTR, {})) for r in caplog.records])
    assert PROPOSER not in logged
