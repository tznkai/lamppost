# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AC2.5: a dummy game source, one module plus one registry line, works end to end through the card path.

The probe plugin lives in `tests/dummy_source.py`. The test adds its registry line with `monkeypatch.setitem`, so the
registry is restored after the test and the production kinds never see the dummy.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from fluxer_client.rest import FluxerREST
from lamppost.store.db import Database
from lamppost_fluxer import card_fields, text
from lamppost.domain import cards
from lamppost.domain.locks import CardLocks
from lamppost_fluxer.config import Config
from lamppost_fluxer.poller import Poller
from lamppost_sources import registry
from lamppost_sources.registry import SourceSettings, build_sources
from tests.dbutil import open_test_db
from tests.dummy_source import DummyProbe
from tests.fakes import FakeFluxerState, make_rest_app

TOKEN = "SENTINEL-TOKEN-dummy"
GAMES = "3001"
GAMES_MESSAGES = f"/api/v1/channels/{GAMES}/messages"
HOST = "127.0.0.1"
PORT = 25565
TITLE = "Dummy card"
ENV = {
    "FLUXER_TOKEN": TOKEN,
    "SESSION_TIME_ZONE": "UTC",
    "FLUXER_INSTANCE_URL": "https://fluxer.invalid",
    "ADMIN_USER_IDS": "1001",
    "GAMES_CHANNEL_ID": GAMES,
}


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


def _card_embeds(state: FakeFluxerState) -> list[dict[str, Any]]:
    posts = [r for r in state.requests if r.method == "POST" and r.path == GAMES_MESSAGES]
    return [r.payload["embeds"][0] for r in posts if r.payload.get("embeds")]


def test_the_dummy_kind_is_absent_until_its_registry_line_is_added() -> None:
    assert "dummy" not in registry.PROBES


async def test_a_one_module_source_shows_its_player_counts_on_the_card(
        db: Database, session: aiohttp.ClientSession, aiohttp_server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(registry.PROBES, "dummy", DummyProbe())
    sources = build_sources(session, SourceSettings())

    # The normal card path: the probe value a `!card set <slug> probe` would carry is validated by card_fields.
    kind, host, port = card_fields.probe(f"dummy {HOST} {PORT}", sources)
    assert (kind, host, port) == ("dummy", HOST, PORT)

    def create(conn: Any) -> int:
        card_id = cards.create_card(conn, slug="dummy", title=TITLE, author_id="1001", now=0)
        cards.set_probe(conn, card_id, cards.ProbeRef(kind, host, port))
        cards.set_state(conn, card_id, "live", 0)
        return card_id

    await db.run(create)

    fluxer = FakeFluxerState()
    fluxer_server = await aiohttp_server(make_rest_app(fluxer))
    rest = FluxerREST(session, f"{str(fluxer_server.make_url('/')).rstrip('/')}/api", TOKEN)
    config = Config.from_env(ENV)
    poller = Poller(db=db, rest=rest, sources=sources, config=config, locks=CardLocks(), clock=lambda: 0.0)

    await poller.tick()

    [embed] = [e for e in _card_embeds(fluxer) if e.get("title") == TITLE]
    values = {field["name"]: field["value"] for field in embed["fields"]}
    assert values[text.FIELD_STATUS] == text.READY_COUNTS.format(online=3, max=10)
