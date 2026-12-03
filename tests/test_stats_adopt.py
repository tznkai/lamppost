# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adopt use case (stats Task 7): an archived server's grid is merged into a re-added one, once, by an admin."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lamppost.domain import cards
from lamppost.domain.policy import Admins
from lamppost.ports import ActorRef, Done, Refused
from lamppost.store.db import Database
from lamppost.usecases.stats import adopt_stats

ADMIN = ActorRef("fake", "1001")
OTHER = ActorRef("fake", "2002")
ADMINS = Admins(frozenset({ADMIN}))
NOW = 1_800_000_000


async def make_server(db: Database, slug: str, *, state: str) -> int:
    def create(conn: Any) -> int:
        card_id = cards.create_card(conn, slug=slug, title=slug.title(), author_id="1000", now=NOW)
        cards.set_state(conn, card_id, state, NOW)
        return card_id

    return await db.run(create)


async def put_grid(db: Database, server_id: int, cells: list[tuple[int, int, float, int]]) -> None:
    def put(conn: Any) -> None:
        conn.executemany("INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, ?, ?, ?, ?)",
                         [(server_id, weekday, slot, total, n) for weekday, slot, total, n in cells])

    await db.run(put)


async def grid_of(db: Database, server_id: int) -> list[tuple[int, int, float, int]]:
    return await db.run(lambda c: c.execute(
        "SELECT weekday, slot, sum, n FROM stat_grid WHERE server_id = ? ORDER BY weekday, slot",
        (server_id,)).fetchall())


async def adopt(db: Database, *, actor: ActorRef, new_id: int, archived_id: int) -> Any:
    return await db.run(lambda c: adopt_stats(c, admins=ADMINS, actor=actor, new_server_id=new_id,
                                              archived_server_id=archived_id, now=NOW))


async def test_adoption_adds_sums_and_counts_and_removes_the_source_grid(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    source = await make_server(db, "old", state="archived")
    target = await make_server(db, "new", state="live")
    await put_grid(db, source, [(0, 10, 6.0, 2), (1, 3, 4.0, 1)])
    await put_grid(db, target, [(0, 10, 2.0, 1)])

    outcome = await adopt(db, actor=ADMIN, new_id=target, archived_id=source)

    assert outcome == Done(target)
    assert await grid_of(db, target) == [(0, 10, 8.0, 3), (1, 3, 4.0, 1)]
    assert await grid_of(db, source) == []
    adoptions = await db.run(lambda c: c.execute(
        "SELECT source_server_id, target_server_id, adopted_at FROM stat_adoption").fetchall())
    assert adoptions == [(source, target, NOW)]


async def test_a_non_admin_is_refused_and_the_grid_is_unchanged(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    source = await make_server(db, "old", state="archived")
    target = await make_server(db, "new", state="live")
    await put_grid(db, source, [(0, 10, 6.0, 2)])
    before = await grid_of(db, source)

    outcome = await adopt(db, actor=OTHER, new_id=target, archived_id=source)

    assert outcome == Refused("not_admin")
    assert await grid_of(db, source) == before
    assert await grid_of(db, target) == []


async def test_the_same_server_twice_is_refused(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "same", state="live")
    await put_grid(db, server, [(0, 10, 6.0, 2)])

    outcome = await adopt(db, actor=ADMIN, new_id=server, archived_id=server)

    assert outcome == Refused("same_server")
    assert await grid_of(db, server) == [(0, 10, 6.0, 2)]


async def test_a_live_source_is_refused_and_the_grid_is_unchanged(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    source = await make_server(db, "still-live", state="live")
    target = await make_server(db, "new", state="live")
    await put_grid(db, source, [(0, 10, 6.0, 2)])

    outcome = await adopt(db, actor=ADMIN, new_id=target, archived_id=source)

    assert outcome == Refused("source_not_archived")
    assert await grid_of(db, source) == [(0, 10, 6.0, 2)]
    assert await grid_of(db, target) == []


async def test_an_archived_target_is_refused(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    source = await make_server(db, "old", state="archived")
    target = await make_server(db, "gone", state="archived")
    await put_grid(db, source, [(0, 10, 6.0, 2)])

    outcome = await adopt(db, actor=ADMIN, new_id=target, archived_id=source)

    assert outcome == Refused("target_not_found")
    assert await grid_of(db, source) == [(0, 10, 6.0, 2)]


async def test_a_second_adoption_of_the_same_source_is_refused(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    source = await make_server(db, "old", state="archived")
    first = await make_server(db, "first", state="live")
    second = await make_server(db, "second", state="live")
    await put_grid(db, source, [(0, 10, 6.0, 2)])
    assert await adopt(db, actor=ADMIN, new_id=first, archived_id=source) == Done(first)

    outcome = await adopt(db, actor=ADMIN, new_id=second, archived_id=source)

    assert outcome == Refused("already_adopted")
    assert await grid_of(db, second) == []
    assert await grid_of(db, first) == [(0, 10, 6.0, 2)]


async def test_a_target_that_does_not_exist_is_refused_and_the_grid_is_unchanged(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    source = await make_server(db, "old", state="archived")
    await put_grid(db, source, [(0, 10, 6.0, 2)])

    outcome = await adopt(db, actor=ADMIN, new_id=999, archived_id=source)

    assert outcome == Refused("target_not_found")
    assert await grid_of(db, source) == [(0, 10, 6.0, 2)]
    assert await db.run(lambda c: c.execute("SELECT count(*) FROM stat_adoption").fetchone()[0]) == 0
