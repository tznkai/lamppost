# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`FluxerReportSink`: the weekly heatmap on each card and active copy, the stored PNG that a repost carries, the fallback
image when an upload is refused, and the skip without Pillow. The fake Fluxer REST answers every call; the database is
real SQLite. The poller gives a real tick, so the minute edits and the reposts run as they do in the bot."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest

import lamppost_draw
from lamppost.domain import subscriptions
from lamppost.logs import FIELDS_ATTR
from lamppost.ports import ShowOutcome, SurfaceRef
from lamppost.stats.template import Block
from lamppost.store.db import Database
from lamppost.views import WeeklyReport
from lamppost_fluxer import bindings, text
from lamppost_fluxer.poller import Poller
from lamppost_fluxer.report_sink import HOME, FluxerReportSink
from tests.dbutil import open_test_db
from tests.fakes import Override
from tests.report_world import build_world
from tests.test_poller import GAMES, GUILD, World, seed, set_title

TEXT_A = "2002"          # a text channel of the community (test_poller's TEXT)
TEXT_B = "2003"
TEXT_PAUSED = "2004"
CARD_MESSAGE = "5001"    # the first message the fake creates: the card's own
HASH = "b" * 64
CARD_PATH = f"/api/v1/channels/{GAMES}/messages/{CARD_MESSAGE}"
PNG_NAME = "heatmap.png"
ATTACH = [{"id": 0, "filename": PNG_NAME}]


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
async def poller(world: World) -> Poller:
    return world.make_poller()


def report(card_id: int, *, insufficient: bool = False) -> WeeklyReport:
    """One report with a single block over the whole day, so every weekday has one cell with a value."""
    return WeeklyReport(server_id=card_id, title="Alpha", week_start="2026-11-23", blocks=(Block(0, 96),),
                        cells=tuple((float(day + 1),) for day in range(7)), busiest=(6, 0), peak=7,
                        hours_played=12.0, insufficient_data=insufficient)


def sink_for(world: World) -> FluxerReportSink:
    return FluxerReportSink(db=world.db, rest=world.rest, config=world.config, locks=world.locks)


async def add_copy(world: World, card_id: int, channel: str, message_id: str, *, paused: bool = False) -> None:
    """Subscribes a channel and stores its copy's message, as the bot would after posting it."""
    world.fluxer.messages[(channel, message_id)] = {"embeds": []}

    def store(conn: sqlite3.Connection) -> None:
        subscriptions.add(conn, card_id, GUILD, channel)
        bindings.set_copy_message(conn, subscriptions.get(conn, card_id, channel).id, message_id, HASH)
        if paused:
            subscriptions.pause(conn, card_id, channel)

    await world.db.run(store)


async def posted_card(world: World, poller: Any, card_id: int) -> None:
    """Posts the card through a real tick, then forgets the requests of that tick."""
    await poller.tick()
    assert await world.db.run(lambda c: bindings.card_message(c, card_id)) is not None
    world.fluxer.requests.clear()


def card_binding(world: World, card_id: int) -> Any:
    return world.db.run(lambda c: bindings.card_message(c, card_id))


def edits(world: World, method: str = "PATCH") -> list[Any]:
    return [r for r in world.fluxer.requests if r.method == method]


def multipart_edits(world: World) -> list[Any]:
    return [r for r in edits(world) if r.content_type == "multipart/form-data"]


async def fallback_rows(world: World, card_id: int) -> dict[int, tuple[str, str]]:
    """sub_id (0 for the card) -> (channel, message) of each fallback the store holds for the card."""
    def read(conn: sqlite3.Connection) -> dict[int, tuple[str, str]]:
        rows = conn.execute("SELECT sub_id, channel_id, message_id FROM fluxer_heatmap_fallback WHERE card_id = ?",
                            (card_id,)).fetchall()
        return {sub: (channel, message) for sub, channel, message in rows}

    return await world.db.run(read)


def alive(world: World, channel: str, message: str) -> bool:
    return (channel, message) in world.fluxer.messages and (channel, message) not in world.fluxer.deleted


async def stored_png(world: World, card_id: int) -> bytes | None:
    return await world.db.run(lambda c: bindings.heatmap(c, card_id))


def records(caplog: pytest.LogCaptureFixture, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == event]


# AC5.5: one multipart edit per surface ----------------------------------------------------------------

async def test_each_card_and_active_copy_gets_one_multipart_edit_and_a_paused_copy_none(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    await add_copy(world, card_id, TEXT_B, "5202")
    await add_copy(world, card_id, TEXT_PAUSED, "5203", paused=True)

    shown = await sink_for(world).publish_weekly([report(card_id)])

    assert shown == 1
    assert sorted(r.path for r in multipart_edits(world)) == sorted([
        CARD_PATH,
        f"/api/v1/channels/{TEXT_A}/messages/5201",
        f"/api/v1/channels/{TEXT_B}/messages/5202",
    ])
    png = await stored_png(world, card_id)
    assert png is not None and png.startswith(b"\x89PNG\r\n\x1a\n")
    for edit in multipart_edits(world):
        assert edit.payload["attachments"] == ATTACH
        assert edit.payload["allowed_mentions"] == {"parse": []}
        assert edit.files == [(PNG_NAME, png)]
    assert world.fluxer.attachments_of(CARD_MESSAGE) == [PNG_NAME]


# AC5.6: a minute edit never sends attachments and the image stays -----------------------------------

async def test_a_minute_edit_after_the_weekly_one_sends_no_attachments_and_keeps_the_image(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await sink_for(world).publish_weekly([report(card_id)])
    world.fluxer.requests.clear()

    await set_title(db, card_id, "Beta")
    await poller.tick()

    [minute] = [r for r in edits(world) if r.path == CARD_PATH]
    assert minute.content_type == "application/json"
    assert "attachments" not in minute.payload
    assert world.fluxer.attachments_of(CARD_MESSAGE) == [PNG_NAME]


# AC5.7: a reposted card carries the stored heatmap ---------------------------------------------------

async def test_a_repost_after_the_weekly_edit_is_multipart_with_the_stored_bytes(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await sink_for(world).publish_weekly([report(card_id)])
    stored = await stored_png(world, card_id)
    world.fluxer.requests.clear()
    world.fluxer.deleted.add((GAMES, CARD_MESSAGE))

    await set_title(db, card_id, "Beta")
    await poller.tick()

    [repost] = [r for r in world.fluxer.requests if r.method == "POST" and r.path.endswith("/messages")
                and r.files]
    assert repost.content_type == "multipart/form-data"
    assert repost.files == [(PNG_NAME, stored)]
    new = await card_binding(world, card_id)
    assert new is not None and new.message_id != CARD_MESSAGE
    assert world.fluxer.attachments_of(new.message_id) == [PNG_NAME]


async def test_a_card_without_a_stored_heatmap_is_posted_as_json(world: World, poller: Any, db: Any) -> None:
    await seed(db, "alpha", title="Alpha")

    await poller.tick()

    [posted] = [r for r in world.fluxer.requests if r.method == "POST"]
    assert posted.content_type == "application/json"
    assert posted.files == []


# AC5.5 and AC5.8: a 404 on the weekly edit means the message is gone; the next tick posts a new one ---

async def test_a_weekly_edit_that_finds_the_card_gone_clears_its_binding_for_the_next_tick(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    world.fluxer.deleted.add((GAMES, CARD_MESSAGE))

    shown = await sink_for(world).publish_weekly([report(card_id)])

    assert shown == 0
    assert await card_binding(world, card_id) is None
    assert await stored_png(world, card_id) is not None   # the image is kept for the repost


# AC5.8: a refused upload gets a fallback image, one admin DM and the old fallback replaced ----------

async def test_a_refused_upload_on_every_surface_posts_one_fallback_each_and_one_admin_dm(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    await add_copy(world, card_id, TEXT_B, "5202")
    world.fluxer.forbid_attachment_edits = True

    shown = await sink_for(world).publish_weekly([report(card_id)])

    assert shown == 1
    assert len(multipart_edits(world)) == 3    # each refused edit was tried once
    rows = await fallback_rows(world, card_id)
    assert sorted(channel for channel, _ in rows.values()) == sorted([GAMES, TEXT_A, TEXT_B])
    assert all(alive(world, channel, message) for channel, message in rows.values())
    alert = text.HEATMAP_FALLBACK_ALERT.format(posted=3, failed=0)
    alerts = [r for r in world.fluxer.requests if r.method == "POST" and r.payload
              and r.payload.get("content") == alert]
    assert len(alerts) == 2                    # one DM to each admin, carrying the count of fallback surfaces


async def test_a_second_weekly_run_replaces_the_fallbacks_so_one_stays_per_surface(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    world.fluxer.forbid_attachment_edits = True
    sink = sink_for(world)

    await sink.publish_weekly([report(card_id)])
    first = await fallback_rows(world, card_id)
    await sink.publish_weekly([report(card_id)])

    now = await fallback_rows(world, card_id)
    assert len(now) == 2                       # one fallback for the card and one for the copy
    assert sorted(now) == sorted(first)        # the same surfaces, so each keeps exactly one row
    for sub, (channel, message) in now.items():
        assert message != first[sub][1]
        assert alive(world, channel, message)
        assert (channel, first[sub][1]) in world.fluxer.deleted


async def test_a_413_refusal_on_one_copy_falls_back_for_that_copy_only(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    await add_copy(world, card_id, TEXT_B, "5202")
    world.fluxer.overrides[f"PATCH /api/v1/channels/{TEXT_A}/messages/5201"] = Override(
        status=413, body=json.dumps({"code": "ATTACHMENT_TOO_LARGE", "message": "too big"}).encode())

    shown = await sink_for(world).publish_weekly([report(card_id)])

    assert shown == 1
    rows = await fallback_rows(world, card_id)
    assert [channel for channel, _ in rows.values()] == [TEXT_A]
    assert await world.db.run(lambda c: bindings.fallback(c, card_id, 0)) is None


async def test_a_fallback_from_last_week_is_deleted_when_this_week_the_upload_succeeds(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    world.fluxer.forbid_attachment_edits = True
    sink = sink_for(world)
    await sink.publish_weekly([report(card_id)])
    old = await world.db.run(lambda c: bindings.fallback(c, card_id, 0))
    assert old is not None
    world.fluxer.forbid_attachment_edits = False

    shown = await sink.publish_weekly([report(card_id)])

    assert shown == 1
    assert (old.channel_id, old.message_id) in world.fluxer.deleted
    assert await world.db.run(lambda c: bindings.fallback(c, card_id, 0)) is None


async def test_an_ordinary_failure_on_an_edit_is_not_a_fallback(
        world: World, poller: Any, db: Any, caplog: pytest.LogCaptureFixture) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    world.fluxer.overrides[f"PATCH {CARD_PATH}"] = Override(status=500, body=b'{"code":"INTERNAL"}')

    caplog.set_level(logging.INFO)
    shown = await sink_for(world).publish_weekly([report(card_id)])

    assert shown == 0
    assert await fallback_rows(world, card_id) == {}
    [failed] = records(caplog, "heatmap_edit_failed")
    assert getattr(failed, FIELDS_ATTR)["code"] == "INTERNAL"


# A channel that refuses every upload, the fallback included: no image shows, and the DM says so ------------

async def test_a_channel_refusing_every_upload_stores_no_fallback_shows_nothing_and_dms_each_admin_once(
        world: World, poller: Any, db: Any, caplog: pytest.LogCaptureFixture) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    world.fluxer.forbid_attachments = True
    caplog.set_level(logging.INFO)

    shown = await sink_for(world).publish_weekly([report(card_id)])

    assert shown == 0                          # nothing showed, so the job announces nothing
    assert await fallback_rows(world, card_id) == {}
    alert = text.HEATMAP_FALLBACK_ALERT.format(posted=0, failed=2)
    alerts = [r for r in world.fluxer.requests if r.method == "POST" and r.payload
              and r.payload.get("content") == alert]
    assert len(alerts) == 2                    # one DM to each admin, with no fallback posted and two that failed
    failed = records(caplog, "heatmap_fallback_failed")
    assert len(failed) == 2
    for record in failed:
        fields = getattr(record, FIELDS_ATTR)
        assert set(fields) == {"card_id", "sub_id", "code"}
        assert fields["code"] == "MISSING_PERMISSIONS"


async def test_the_alert_counts_the_fallbacks_posted_apart_from_the_ones_that_failed(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    await add_copy(world, card_id, TEXT_B, "5202")
    world.fluxer.overrides[f"POST /api/v1/channels/{TEXT_B}/messages"] = Override(
        status=403, body=b'{"code":"MISSING_PERMISSIONS","message":"Missing Permissions"}')
    world.fluxer.forbid_attachment_edits = True

    await sink_for(world).publish_weekly([report(card_id)])

    alert = text.HEATMAP_FALLBACK_ALERT.format(posted=2, failed=1)
    alerts = [r for r in world.fluxer.requests if r.method == "POST" and r.payload
              and r.payload.get("content") == alert]
    assert len(alerts) == 2
    assert sorted(channel for channel, _ in (await fallback_rows(world, card_id)).values()) == sorted([GAMES, TEXT_A])


# AC5.10: without Pillow the report is skipped and logged once --------------------------------------

async def test_without_pillow_nothing_is_drawn_or_sent_and_the_skip_is_logged_once(
        world: World, poller: Any, db: Any, caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    monkeypatch.setattr(lamppost_draw, "available", lambda: False)
    caplog.set_level(logging.INFO)
    sink = sink_for(world)

    first = await sink.publish_weekly([report(card_id)])
    second = await sink.publish_weekly([report(card_id)])

    assert (first, second) == (0, 0)
    assert world.fluxer.requests == []
    assert await stored_png(world, card_id) is None
    assert len(records(caplog, "heatmap_unavailable")) == 1


async def test_the_card_still_posts_in_a_tick_when_the_heatmap_is_skipped(
        world: World, poller: Any, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    monkeypatch.setattr(lamppost_draw, "available", lambda: False)
    await sink_for(world).publish_weekly([report(card_id)])

    await poller.tick()

    assert await card_binding(world, card_id) is not None


# AC7.1: the records carry ids, counts and codes only -------------------------------------------------

async def test_the_heatmap_records_carry_no_title_host_or_url(
        world: World, poller: Any, db: Any, caplog: pytest.LogCaptureFixture) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    world.fluxer.forbid_attachment_edits = True
    caplog.set_level(logging.INFO)

    await sink_for(world).publish_weekly([report(card_id)])

    heatmap = [r for r in caplog.records if r.getMessage().startswith("heatmap_")]
    assert {r.getMessage() for r in heatmap} >= {"heatmap_published", "heatmap_fallback"}
    allowed = {"card_id", "sub_id", "channel_id", "count", "code", "reason"}
    for record in heatmap:
        fields = getattr(record, FIELDS_ATTR, {})
        assert set(fields) <= allowed
        assert not any(isinstance(v, str) and ("http" in v or "Alpha" in v) for v in fields.values())


# Retiring a surface deletes its fallback message and forgets its row ------------------------------

async def test_unsubscribing_a_copy_deletes_its_fallback_message_and_row(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    world.fluxer.forbid_attachment_edits = True
    await sink_for(world).publish_weekly([report(card_id)])
    [(sub_id, (channel, message))] = [(s, v) for s, v in (await fallback_rows(world, card_id)).items() if s != 0]

    outcome = await poller.chat.retire(SurfaceRef(kind="copy", object_id=card_id, scope_sub_id=sub_id))

    assert outcome == ShowOutcome.GONE
    assert (channel, message) in world.fluxer.deleted
    assert sub_id not in await fallback_rows(world, card_id)


async def test_retiring_the_home_card_deletes_its_fallback_even_when_the_fallback_is_already_gone(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    world.fluxer.forbid_attachment_edits = True
    await sink_for(world).publish_weekly([report(card_id)])
    [(channel, message)] = [(c, m) for s, (c, m) in (await fallback_rows(world, card_id)).items() if s == 0]
    world.fluxer.deleted.add((channel, message))

    await poller.chat.retire(SurfaceRef(kind="server", object_id=card_id))

    assert await fallback_rows(world, card_id) == {}


# A card or copy posted with the stored image, into a channel that refuses uploads -------------------------

def posts_of(world: World, path: str) -> list[Any]:
    return [r for r in world.fluxer.requests if r.method == "POST" and r.path == path]


async def test_a_home_repost_refused_its_image_is_posted_again_as_json_so_the_card_comes_back(
        world: World, poller: Any, db: Any, caplog: pytest.LogCaptureFixture) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await sink_for(world).publish_weekly([report(card_id)])
    world.fluxer.requests.clear()
    world.fluxer.forbid_attachments = True
    world.fluxer.deleted.add((GAMES, CARD_MESSAGE))
    caplog.set_level(logging.INFO)

    await set_title(db, card_id, "Beta")
    await poller.tick()

    [refused] = records(caplog, "card_repost_without_image")
    assert refused.levelno == logging.WARNING
    assert getattr(refused, FIELDS_ATTR) == {"card_id": card_id, "channel_id": GAMES, "sub_id": HOME,
                                             "code": "MISSING_PERMISSIONS"}

    posts = [r for r in world.fluxer.requests if r.method == "POST" and r.path.endswith("/messages")]
    assert [(r.content_type, bool(r.files), r.status) for r in posts] == [
        ("multipart/form-data", True, 403),
        ("application/json", False, 200),
    ]
    new = await card_binding(world, card_id)
    assert new is not None and new.message_id != CARD_MESSAGE
    assert world.fluxer.attachments_of(new.message_id) == []


async def test_a_copy_repost_refused_its_image_is_posted_again_as_json_and_is_not_paused(
        world: World, poller: Any, db: Any, caplog: pytest.LogCaptureFixture) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await add_copy(world, card_id, TEXT_A, "5201")
    await sink_for(world).publish_weekly([report(card_id)])
    world.fluxer.requests.clear()
    world.fluxer.forbid_attachments = True
    world.fluxer.deleted.add((TEXT_A, "5201"))
    caplog.set_level(logging.INFO)

    await poller.tick()

    posts = posts_of(world, f"/api/v1/channels/{TEXT_A}/messages")
    assert [(r.content_type, r.status) for r in posts] == [("multipart/form-data", 403), ("application/json", 200)]
    sub = await world.db.run(lambda c: subscriptions.get(c, card_id, TEXT_A))
    assert sub is not None and sub.paused is False
    assert await world.db.run(lambda c: bindings.copy_message(c, sub.id)) is not None
    [refused] = records(caplog, "card_repost_without_image")
    assert refused.levelno == logging.WARNING
    assert set(getattr(refused, FIELDS_ATTR)) == {"card_id", "channel_id", "sub_id", "code"}
    assert getattr(refused, FIELDS_ATTR) == {"card_id": card_id, "channel_id": TEXT_A, "sub_id": sub.id,
                                             "code": "MISSING_PERMISSIONS"}


async def test_a_new_subscription_posted_once_a_png_is_stored_is_posted_as_json_and_is_not_paused(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await sink_for(world).publish_weekly([report(card_id)])
    world.fluxer.requests.clear()
    world.fluxer.forbid_attachments = True
    await world.db.run(lambda c: subscriptions.add(c, card_id, GUILD, TEXT_B))

    await poller.tick()

    posts = posts_of(world, f"/api/v1/channels/{TEXT_B}/messages")
    assert [(r.content_type, r.status) for r in posts] == [("multipart/form-data", 403), ("application/json", 200)]
    sub = await world.db.run(lambda c: subscriptions.get(c, card_id, TEXT_B))
    assert sub is not None and sub.paused is False
    assert await world.db.run(lambda c: bindings.copy_message(c, sub.id)) is not None


async def test_a_genuine_403_on_a_copy_post_with_a_stored_png_still_pauses_the_copy(
        world: World, poller: Any, db: Any) -> None:
    card_id = await seed(db, "alpha", title="Alpha")
    await posted_card(world, poller, card_id)
    await sink_for(world).publish_weekly([report(card_id)])
    world.fluxer.requests.clear()
    # Refused with and without the image: the retry is refused too, so this is no attachment refusal.
    world.fluxer.overrides[f"POST /api/v1/channels/{TEXT_B}/messages"] = Override(
        status=403, body=b'{"code":"MISSING_PERMISSIONS","message":"Missing Permissions"}')
    await world.db.run(lambda c: subscriptions.add(c, card_id, GUILD, TEXT_B))

    await poller.tick()

    posts = posts_of(world, f"/api/v1/channels/{TEXT_B}/messages")
    assert [(r.content_type, r.status) for r in posts] == [("multipart/form-data", 403), ("application/json", 403)]
    sub = await world.db.run(lambda c: subscriptions.get(c, card_id, TEXT_B))
    assert sub is not None and sub.paused is True
