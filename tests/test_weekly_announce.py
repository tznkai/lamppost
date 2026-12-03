# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The weekly announcement (AC5.9): one message with no mentions, to STATS_ANNOUNCE_CHANNEL_ID, which defaults to the
games channel. In the games channel it arms the board check, as a message there does, so the board is posted again below
it. The last test runs the weekly job end to end with the Fluxer sink and the chat, on the fake REST."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
import pytest

from lamppost.domain import cards
from lamppost.jobs.stats_jobs import WeeklyReportJob
from lamppost.logs import FIELDS_ATTR
from lamppost.ports import Delivery, Notice, PlaceRef
from lamppost.stats.schedule import parse_weekly_at
from lamppost.stats.template import parse_template
from lamppost.store.db import Database
from lamppost_fluxer import bindings, notify, text
from lamppost_fluxer.report_sink import FluxerReportSink
from tests import fluxer_seed
from tests.dbutil import open_test_db
from tests.fakes import Override, Recorded
from tests.report_world import BOARD_MESSAGE, build_world
from tests.test_poller import GAMES, World, seed
from tests.test_report_sink import report

ANNOUNCE_CHANNEL = "4001"
UTC_ZONE = ZoneInfo("UTC")
SPEC = parse_weekly_at("MON 09:00")
BLOCKS = parse_template("02:00,08:00,15:00-24:00/15m")
MONDAY_0900 = int(datetime(2026, 11, 30, 9, 0, tzinfo=UTC).timestamp())
CARD_MESSAGE = "5001"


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
    return await build_world(db, session, aiohttp_server)


@pytest.fixture
async def poller(world: World) -> Any:
    return world.make_poller()


def notice(servers: int = 2) -> Notice:
    return Notice("weekly_stats_updated", counts={"servers": servers})


def posts_to(world: World, channel: str) -> list[Recorded]:
    path = f"/api/v1/channels/{channel}/messages"
    return [r for r in world.fluxer.requests if r.method == "POST" and r.path == path]


def board_posts(world: World) -> list[Recorded]:
    return [r for r in posts_to(world, GAMES)
            if r.payload.get("embeds") and r.payload["embeds"][0].get("title") == text.BOARD_TITLE]


def clear(world: World) -> None:
    world.fluxer.requests.clear()


async def forget_seeded_board(world: World, db: Database) -> None:
    """The shared world stores a board whose id is larger than any the fake assigns, so it would always read as the newest
    message. These tests post their own board first, so the newest message is the one they choose."""
    world.fluxer.messages.pop((GAMES, BOARD_MESSAGE), None)
    await db.run(lambda c: c.execute("DELETE FROM fluxer_board_message"))


# AC5.9: where the announcement goes, and what it says --------------------------------------------------

async def test_the_announcement_goes_to_the_games_channel_and_mentions_nobody(world: World, poller: Any) -> None:
    delivered = await poller.chat.announce(PlaceRef(notify.CHAT, GAMES), notice(2))

    assert delivered == Delivery.DELIVERED
    [sent] = posts_to(world, GAMES)
    assert sent.payload == {"content": text.WEEKLY_STATS_UPDATED.format(servers=2),
                            "allowed_mentions": {"parse": []}}
    assert "@" not in sent.payload["content"]
    assert "<@" not in sent.payload["content"]


async def test_the_announce_channel_is_the_games_channel_unless_it_is_set(db: Database, session: Any,
                                                                          aiohttp_server: Any) -> None:
    default = await build_world(db, session, aiohttp_server)
    assert default.config.stats_announce_channel_id == GAMES
    await default.make_poller().chat.announce(
        PlaceRef(notify.CHAT, default.config.stats_announce_channel_id), notice())
    assert len(posts_to(default, GAMES)) == 1


async def test_a_set_announce_channel_takes_the_announcement(db: Database, session: Any, aiohttp_server: Any) -> None:
    world = await build_world(db, session, aiohttp_server, STATS_ANNOUNCE_CHANNEL_ID=ANNOUNCE_CHANNEL)
    place = PlaceRef(notify.CHAT, world.config.stats_announce_channel_id)

    delivered = await world.make_poller().chat.announce(place, notice())

    assert delivered == Delivery.DELIVERED
    [sent] = posts_to(world, ANNOUNCE_CHANNEL)
    assert sent.payload["allowed_mentions"] == {"parse": []}
    assert posts_to(world, GAMES) == []


# The board is posted again below an announcement in the games channel ------------------------------------

async def test_an_announcement_in_the_games_channel_makes_the_next_check_repost_the_board_below_it(
        world: World, poller: Any, db: Database) -> None:
    await forget_seeded_board(world, db)
    await poller.tick()                # posts the board, which is then the newest message
    await poller.tick()                # the startup check finds the board newest: nothing to do
    clear(world)

    await poller.chat.announce(PlaceRef(notify.CHAT, GAMES), notice())
    await poller.tick()

    [reposted] = board_posts(world)
    assert posts_to(world, GAMES)[-1] is reposted   # the board is the last message in the channel


async def test_an_announcement_elsewhere_does_not_arm_the_board_check(world: World, poller: Any,
                                                                     db: Database) -> None:
    await forget_seeded_board(world, db)
    await poller.tick()
    await poller.tick()
    clear(world)

    await poller.chat.announce(PlaceRef(notify.CHAT, ANNOUNCE_CHANNEL), notice())
    await poller.tick()

    assert board_posts(world) == []


async def test_a_fallback_image_in_the_games_channel_makes_the_next_check_repost_the_board_below_it(
        db: Database, session: Any, aiohttp_server: Any) -> None:
    """The bot's own messages never reach the chat's message handler, so the sink arms the board check itself. The
    announcement goes to another channel here, so only the fallback can arm the check."""
    world = await build_world(db, session, aiohttp_server, STATS_ANNOUNCE_CHANNEL_ID=ANNOUNCE_CHANNEL)
    poller = world.make_poller()
    card_id = await seed(db, "alpha", title="Alpha")
    await forget_seeded_board(world, db)
    await poller.tick()                # posts the card, then the board, which is the newest message
    await poller.tick()                # the startup check finds the board newest: nothing to do
    world.fluxer.forbid_attachment_edits = True   # the weekly edit is refused, the fallback is a new message
    sink = FluxerReportSink(db=db, rest=world.rest, config=world.config, locks=world.locks,
                            arm_board=poller.chat.on_games_message)
    clear(world)

    shown = await sink.publish_weekly([report(card_id)])
    await poller.tick()

    assert shown == 1
    [reposted] = board_posts(world)
    assert posts_to(world, GAMES)[-1] is reposted   # the board is below the fallback image again


# Failures keep the contract: DELIVERED or UNDELIVERABLE, never a raise ------------------------------------

async def test_an_unknown_notice_is_undeliverable_and_posts_nothing(world: World, poller: Any) -> None:
    delivered = await poller.chat.announce(PlaceRef(notify.CHAT, GAMES), Notice("something_else"))

    assert delivered == Delivery.UNDELIVERABLE
    assert posts_to(world, GAMES) == []


async def test_a_refused_announcement_is_undeliverable_and_logged_with_its_type_only(
        world: World, poller: Any, caplog: pytest.LogCaptureFixture) -> None:
    world.fluxer.overrides[f"POST /api/v1/channels/{GAMES}/messages"] = Override(
        status=403, body=b'{"code":"MISSING_PERMISSIONS","message":"Missing Permissions"}')
    caplog.set_level(logging.WARNING)

    delivered = await poller.chat.announce(PlaceRef(notify.CHAT, GAMES), notice())

    assert delivered == Delivery.UNDELIVERABLE
    [failed] = [r for r in caplog.records if r.getMessage() == "weekly_announce_failed"]
    assert getattr(failed, FIELDS_ATTR) == {"channel_id": GAMES, "reason": "FluxerHTTPError"}


# AC5.9 end to end: the weekly job, the sink and the chat -------------------------------------------------

async def test_the_weekly_job_announces_once_a_week_after_the_heatmap_is_on_the_card(
        world: World, poller: Any, db: Database) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    world.fluxer.messages[(GAMES, CARD_MESSAGE)] = {"embeds": []}

    def store(conn: Any) -> None:
        cards.set_probe(conn, card_id, cards.ProbeRef("minecraft", "alpha-host", 25565))
        fluxer_seed.card(conn, card_id, GAMES, CARD_MESSAGE, "c" * 64)

    await db.run(store)
    job = WeeklyReportJob(
        db, sinks=[FluxerReportSink(db=db, rest=world.rest, config=world.config, locks=world.locks)],
        chats=[poller.chat], announce_place=PlaceRef(notify.CHAT, GAMES), spec=SPEC, tz=UTC_ZONE, blocks=BLOCKS,
        clock=lambda: float(MONDAY_0900 + 60))

    await job.run()
    await job.run()

    [edit] = [r for r in world.fluxer.requests if r.method == "PATCH" and r.content_type == "multipart/form-data"]
    assert edit.path == f"/api/v1/channels/{GAMES}/messages/{CARD_MESSAGE}"
    announcements = [r for r in posts_to(world, GAMES) if r.payload.get("content") == text.WEEKLY_STATS_UPDATED.format(
        servers=1)]
    assert len(announcements) == 1
    assert await db.run(lambda c: bindings.card_message(c, card_id)) is not None
