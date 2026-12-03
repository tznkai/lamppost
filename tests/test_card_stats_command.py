# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`!card stats adopt <new> <old>`: an admin moves an archived card's player statistics into a live card. Each refusal of
the core use case, and an unknown slug, gets its own reply and changes nothing. The database is real SQLite, and the fake
Fluxer REST answers the replies."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from lamppost.domain import cards
from lamppost.store.db import Database
from lamppost_fluxer import card_commands, text
from lamppost_fluxer.card_commands import SUBCOMMANDS
from tests.dbutil import open_test_db
from tests.fakes import FakeFluxerState, make_rest_app
from tests.test_card_commands import World, build, make_message

GUILD = "1001"
ADMIN = "1001"
NON_ADMIN = "2002"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = open_test_db(tmp_path / "panel.db")
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
async def session() -> AsyncIterator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession() as client:
        yield client


@pytest.fixture
async def world(db: Database, session: aiohttp.ClientSession, aiohttp_server: Any) -> World:
    state = FakeFluxerState()
    server = await aiohttp_server(make_rest_app(state))
    return await build(db, state, str(server.make_url("/")).rstrip("/"), session)


def make_card(conn: sqlite3.Connection, slug: str, state: str) -> int:
    card_id = cards.create_card(conn, slug=slug, title=slug.title(), author_id=ADMIN, now=1)
    cards.set_state(conn, card_id, state, 1)
    return card_id


def give_grid(conn: sqlite3.Connection, card_id: int, *, total: float, n: int) -> None:
    conn.execute("INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, 0, 0, ?, ?)",
                 (card_id, total, n))


def stats_state(conn: sqlite3.Connection) -> tuple[list[tuple], list[tuple]]:
    grid = conn.execute("SELECT server_id, weekday, slot, sum, n FROM stat_grid ORDER BY server_id").fetchall()
    adoption = conn.execute("SELECT source_server_id, target_server_id FROM stat_adoption").fetchall()
    return grid, adoption


async def snapshot(world: World) -> tuple[list[tuple], list[tuple]]:
    return await world.db.run(stats_state)


async def two_cards(world: World, *, new_state: str = "live", old_state: str = "archived") -> tuple[int, int]:
    def create(conn: sqlite3.Connection) -> tuple[int, int]:
        new = make_card(conn, "alpha", new_state)
        old = make_card(conn, "beta", old_state)
        give_grid(conn, old, total=4.0, n=2)
        return new, old

    return await world.db.run(create)


# Success: the grid moves -----------------------------------------------------------------------------

async def test_an_admin_adopts_an_archived_cards_stats_into_a_live_card(world: World) -> None:
    new, old = await two_cards(world)

    await world.run("!card stats adopt alpha beta")

    assert world.last_reply() == text.CARD_STATS_ADOPTED
    grid, adoption = await snapshot(world)
    assert grid == [(new, 0, 0, 4.0, 2)]
    assert adoption == [(old, new)]


# Each refusal: its own reply, and nothing changed ------------------------------------------------------

async def test_adopting_a_card_into_itself_is_refused_and_changes_nothing(world: World) -> None:
    await two_cards(world)
    before = await snapshot(world)

    await world.run("!card stats adopt beta beta")

    assert world.last_reply() == text.CARD_STATS_ADOPT_SAME
    assert await snapshot(world) == before


async def test_adopting_a_card_that_is_not_archived_is_refused_and_changes_nothing(world: World) -> None:
    await two_cards(world, old_state="live")
    before = await snapshot(world)

    await world.run("!card stats adopt alpha beta")

    assert world.last_reply() == text.CARD_STATS_ADOPT_NOT_ARCHIVED
    assert await snapshot(world) == before


async def test_adopting_into_an_archived_card_is_refused_and_changes_nothing(world: World) -> None:
    await two_cards(world, new_state="archived", old_state="archived")
    before = await snapshot(world)

    await world.run("!card stats adopt alpha beta")

    assert world.last_reply() == text.CARD_STATS_ADOPT_TARGET_NOT_FOUND
    assert await snapshot(world) == before


async def test_a_second_adoption_of_the_same_archived_card_is_refused_and_changes_nothing(world: World) -> None:
    await two_cards(world)
    await world.run("!card stats adopt alpha beta")
    before = await snapshot(world)

    def third(conn: sqlite3.Connection) -> None:
        make_card(conn, "gamma", "live")

    await world.db.run(third)
    await world.run("!card stats adopt gamma beta")

    assert world.last_reply() == text.CARD_STATS_ADOPT_ALREADY
    assert await snapshot(world) == before


async def test_an_unknown_slug_is_refused_and_changes_nothing(world: World) -> None:
    await two_cards(world)
    before = await snapshot(world)

    await world.run("!card stats adopt nobody beta")

    assert world.last_reply() == text.NO_SUCH_CARD
    assert await snapshot(world) == before


async def test_a_non_admin_is_refused_by_the_use_case_when_the_command_reaches_it(world: World) -> None:
    # The admin path refuses a non-admin before this handler runs. This calls the handler directly, so the use case's own
    # check is the one that answers.
    await two_cards(world)
    before = await snapshot(world)

    await card_commands.handle("stats adopt alpha beta", make_message("", author=NON_ADMIN), world.ctx)

    assert world.last_reply() == text.CARD_STATS_ADOPT_NOT_ADMIN
    assert await snapshot(world) == before


# Usage and help --------------------------------------------------------------------------------------

async def test_a_stats_command_with_the_wrong_shape_gets_the_usage_and_changes_nothing(world: World) -> None:
    await two_cards(world)
    before = await snapshot(world)

    for command in ("!card stats", "!card stats adopt alpha", "!card stats show alpha beta"):
        await world.run(command)
        assert world.last_reply() == text.CARD_STATS_USAGE, command
    assert await snapshot(world) == before


def test_the_stats_subcommand_is_listed_in_the_help_and_in_the_subcommands() -> None:
    assert "stats" in SUBCOMMANDS
    assert "!card stats adopt <new> <old>" in text.HELP_COMMANDS
