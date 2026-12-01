# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core `sessions.delete_unshown`, the startup cleanup's delete: a weekly occurrence that is cleared unmarks its
predecessor only when it has not posted its own successor, a cleared occurrence whose predecessor is gone reports its
series as ended, and the guards hold (only upcoming rows, missing ids are skipped). Imports only the core."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lamppost.domain import cards, sessions
from lamppost.store.db import Database
from tests.dbutil import open_test_db

GUILD = "2001"
CHANNEL = "3200"
PROPOSER = "6201"
ADMIN = "1001"
S = 1_800_000_000
HOUR = 3600
DAY = 86400
WEEK = 7 * DAY
LEN = 2 * DAY          # longer than the 24 h recurrence lead, so an occurrence can post its successor while upcoming
NOW = S + WEEK + DAY + 60


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = open_test_db(tmp_path / "delete_unshown.db")
    try:
        yield database
    finally:
        database.close()


def add(conn: Any, card: int, starts: int, *, recurrence: str | None = "weekly", series_id: int | None = None,
        ends: int | None = None) -> int:
    return sessions.add(conn, card_id=card, guild_id=GUILD, channel_id=CHANNEL, starts_at=starts,
                        ends_at=ends if ends is not None else starts + LEN, proposer_id=PROPOSER, now=1,
                        proposer_cap=False, recurrence=recurrence, series_id=series_id)


def seed_card(conn: Any) -> int:
    card = cards.create_card(conn, slug="lobby", title="Lobby", author_id=ADMIN, now=1)
    cards.set_state(conn, card, "live", 1)
    return card


def marks(conn: Any) -> dict[int, int]:
    """Every row's next_posted flag, so a test can show that no other row changed."""
    return {row[0]: row[1] for row in conn.execute("SELECT id, next_posted FROM sessions").fetchall()}


def due_ids(conn: Any) -> list[int]:
    return [s.id for s in sessions.recurrence_due(conn, NOW)]


async def test_a_cleared_occurrence_that_posted_its_successor_keeps_its_predecessor_marked(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int, int]:
        card = seed_card(conn)
        p = add(conn, card, S)
        assert sessions.mark_next_posted_if(conn, p)
        d = add(conn, card, S + WEEK, series_id=p)
        assert sessions.mark_next_posted_if(conn, d)       # D is still upcoming and has posted its successor E
        e = add(conn, card, S + 2 * WEEK, series_id=p)
        return p, d, e

    p, d, _ = await db.run(seed)

    result = await db.run(lambda c: sessions.delete_unshown(c, [d]))

    assert await db.run(lambda c: marks(c)[p]) == 1         # the predecessor stays marked: E is already posted
    assert await db.run(due_ids) == []                      # a session-jobs run re-posts nothing
    assert result.removed == [d]
    assert result.series_ended == []


async def test_a_cleared_first_occurrence_unmarks_nothing(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        card = seed_card(conn)
        other = add(conn, card, S - WEEK)                     # another series, its first occurrence posted
        assert sessions.mark_next_posted_if(conn, other)
        first = add(conn, card, S)
        return other, first

    other, first = await db.run(seed)
    before = await db.run(marks)

    result = await db.run(lambda c: sessions.delete_unshown(c, [first]))

    assert result.removed == [first]
    assert result.series_ended == []                        # a first occurrence has no series that could end
    after = await db.run(marks)
    assert after == {k: v for k, v in before.items() if k != first}
    assert after[other] == 1


async def test_a_cleared_non_weekly_row_in_a_series_unmarks_nothing(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        card = seed_card(conn)
        p = add(conn, card, S)
        assert sessions.mark_next_posted_if(conn, p)
        d = add(conn, card, S + WEEK, recurrence=None, series_id=p)
        return p, d

    p, d = await db.run(seed)
    before = await db.run(marks)

    result = await db.run(lambda c: sessions.delete_unshown(c, [d]))

    assert result.removed == [d]
    assert result.series_ended == []
    assert await db.run(marks) == {k: v for k, v in before.items() if k != d}
    assert (await db.run(marks))[p] == 1


async def test_a_non_upcoming_id_is_not_deleted(db: Database) -> None:
    def seed(conn: Any) -> int:
        card = seed_card(conn)
        ended = add(conn, card, S, recurrence=None)
        sessions.end_if(conn, ended, S + HOUR)
        return ended

    ended = await db.run(seed)

    result = await db.run(lambda c: sessions.delete_unshown(c, [ended]))

    assert result.removed == []
    kept = await db.run(lambda c: sessions.get(c, ended))
    assert kept is not None and kept.state == "ended"


async def test_an_id_that_no_longer_exists_is_skipped(db: Database) -> None:
    def seed(conn: Any) -> int:
        return add(conn, seed_card(conn), S, recurrence=None)

    live = await db.run(seed)
    missing = live + 1000

    result = await db.run(lambda c: sessions.delete_unshown(c, [missing, live]))

    assert result.removed == [live]
    assert result.series_ended == []


async def test_a_cleared_occurrence_whose_predecessor_is_gone_ends_its_series(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        card = seed_card(conn)
        p = add(conn, card, S)
        assert sessions.mark_next_posted_if(conn, p)
        d = add(conn, card, S + WEEK, series_id=p)
        # Stand in for the retention purge, which deletes a closed predecessor that has posted its successor.
        conn.execute("DELETE FROM sessions WHERE id = ?", (p,))
        return p, d

    _, d = await db.run(seed)

    result = await db.run(lambda c: sessions.delete_unshown(c, [d]))

    assert result.removed == [d]
    assert result.series_ended == [d]


async def test_a_cleared_occurrence_that_posted_its_successor_does_not_end_a_series_with_no_predecessor(
        db: Database) -> None:
    def seed(conn: Any) -> int:
        card = seed_card(conn)
        p = add(conn, card, S)
        assert sessions.mark_next_posted_if(conn, p)
        d = add(conn, card, S + WEEK, series_id=p)
        assert sessions.mark_next_posted_if(conn, d)
        conn.execute("DELETE FROM sessions WHERE id = ?", (p,))
        return d

    d = await db.run(seed)

    result = await db.run(lambda c: sessions.delete_unshown(c, [d]))

    assert result.removed == [d]
    assert result.series_ended == []
