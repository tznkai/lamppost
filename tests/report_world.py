# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The world the weekly-report tests share: the fake Fluxer REST, a real database and the poller's card locks. A stored
board keeps the first post in the games channel at card message 5001, as in the poller tests."""

from __future__ import annotations

from typing import Any

import aiohttp

from fluxer_client.rest import FluxerREST
from lamppost.domain.locks import CardLocks
from lamppost.store.db import Database
from lamppost_sources.registry import Sources
from tests import fluxer_seed
from tests.fake_ptero import FakePanelState
from tests.fakes import FakeFluxerState, make_rest_app
from tests.test_poller import GAMES, TOKEN, FakeClock, StubProbe, World, config_for

BOARD_MESSAGE = "8999999"


async def build_world(db: Database, session: aiohttp.ClientSession, aiohttp_server: Any, **env: str) -> World:
    fluxer = FakeFluxerState()
    fluxer_server = await aiohttp_server(make_rest_app(fluxer))
    rest = FluxerREST(session, f"{str(fluxer_server.make_url('/')).rstrip('/')}/api", TOKEN)
    fluxer.messages[(GAMES, BOARD_MESSAGE)] = {"embeds": []}
    await db.run(lambda c: fluxer_seed.board(c, GAMES, BOARD_MESSAGE, "0" * 64))
    probe = StubProbe()
    return World(db=db, rest=rest, fluxer=fluxer, panel=FakePanelState(servers={}), clock=FakeClock(),
                 config=config_for(**env), sources=Sources(managers={}, probes={"stub": probe}), locks=CardLocks(),
                 probe=probe)
