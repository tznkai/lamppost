# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer side of the session surfaces: retire, the session notices' wording, and a FluxerChat with no session
surfaces wired. A real database and config; the REST calls are recorded by a small fake."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fluxer_client.rest import FluxerHTTPError
from lamppost.domain import cards, sessions
from lamppost.ports import ActorRef, Delivery, Notice, ShowOutcome, SurfaceRef
from lamppost.views import SessionView
from lamppost_fluxer import bindings, text
from lamppost_fluxer.chat import FluxerChat
from lamppost_fluxer.config import Config
from lamppost_fluxer.games import GamesGuild
from lamppost_fluxer.pacer import ChannelPacer
from lamppost_fluxer.session_chat import SessionChat
from lamppost_fluxer.session_post import SessionPost
from tests.dbutil import open_test_db

GAMES = "1001"
CHANNEL = "1002"
ADMIN = "1003"
USER = "1004"
MESSAGE = "1005"
NOW = 1_900_000_000


class FakeRest:
    """Records the calls the session surfaces make. `fail_delete` is the status a delete raises, if set."""

    def __init__(self, fail_delete: int | None = None) -> None:
        self.fail_delete = fail_delete
        self.deleted: list[tuple[str, str]] = []
        self.sent: list[tuple[str, str]] = []

    async def delete_message(self, channel_id: str, message_id: str) -> None:
        self.deleted.append((channel_id, message_id))
        if self.fail_delete is not None:
            raise FluxerHTTPError(self.fail_delete, None, "fake")

    async def open_dm(self, user_id: str) -> str:
        return f"dm-{user_id}"

    async def send_message(self, channel_id: str, **kwargs: Any) -> dict[str, str]:
        self.sent.append((channel_id, kwargs.get("content", "")))
        return {"id": "1006"}


def _config() -> Config:
    env = {"FLUXER_TOKEN": "token-for-tests", "SESSION_TIME_ZONE": "UTC", "FLUXER_INSTANCE_URL": "https://fluxer.invalid",
           "ADMIN_USER_IDS": ADMIN, "GAMES_CHANNEL_ID": GAMES}
    return Config.from_env(env)


async def _world(tmp_path: Path, rest: FakeRest) -> tuple[Any, SessionPost, SessionChat]:
    config = _config()
    db = open_test_db(tmp_path / "panel.db")

    def seed(conn: Any) -> None:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        sessions.add(conn, card_id=card_id, guild_id="2001", channel_id=CHANNEL, starts_at=NOW + 3600,
                     ends_at=NOW + 7200, proposer_id=USER, now=NOW)
        bindings.set_session_message(conn, 1, MESSAGE)

    await db.run(seed)
    post = SessionPost(db=db, rest=rest, config=config, pacer=ChannelPacer())  # type: ignore[arg-type]
    return db, post, SessionChat(db=db, rest=rest, config=config, session_post=post)  # type: ignore[arg-type]


async def test_retire_is_unsupported_for_a_session_and_deletes_nothing(tmp_path: Path) -> None:
    rest = FakeRest()
    db, _post, chat = await _world(tmp_path, rest)
    assert await chat.retire(SurfaceRef("session", 1)) is ShowOutcome.FAILED
    assert rest.deleted == []
    assert await db.run(lambda c: bindings.session_message(c, 1)) == MESSAGE


async def test_retire_of_a_session_keeps_its_binding_even_when_the_message_is_gone(tmp_path: Path) -> None:
    rest = FakeRest(fail_delete=404)
    db, _post, chat = await _world(tmp_path, rest)
    assert await chat.retire(SurfaceRef("session", 1)) is ShowOutcome.FAILED
    assert rest.deleted == []
    assert await db.run(lambda c: bindings.session_message(c, 1)) == MESSAGE


async def test_retire_of_a_session_keeps_its_binding_when_a_delete_would_fail(tmp_path: Path) -> None:
    rest = FakeRest(fail_delete=500)
    db, _post, chat = await _world(tmp_path, rest)
    assert await chat.retire(SurfaceRef("session", 1)) is ShowOutcome.FAILED
    assert rest.deleted == []
    assert await db.run(lambda c: bindings.session_message(c, 1)) == MESSAGE


async def test_a_session_notice_with_no_wording_is_undelivered_and_sends_nothing(tmp_path: Path) -> None:
    rest = FakeRest()
    _db, _post, chat = await _world(tmp_path, rest)
    delivery = await chat.notify(ActorRef("fluxer", USER), Notice("session_no_such_reason", session_id=1))
    assert delivery is Delivery.UNDELIVERABLE
    assert rest.sent == []


async def test_a_series_stopped_notice_names_the_card(tmp_path: Path) -> None:
    rest = FakeRest()
    _db, _post, chat = await _world(tmp_path, rest)
    delivery = await chat.notify(ActorRef("fluxer", USER), Notice("session_series_stopped", session_id=1))
    assert delivery is Delivery.DELIVERED
    assert rest.sent == [(f"dm-{USER}", text.SESSION_SERIES_STOPPED.format(card="Minecraft"))]


async def test_a_chat_with_no_session_surfaces_wired_shows_and_notifies_nothing(tmp_path: Path) -> None:
    rest = FakeRest()
    config = _config()
    db = open_test_db(tmp_path / "panel.db")
    chat = FluxerChat(db=db, rest=rest, config=config, games_guild=GamesGuild(rest, config),  # type: ignore[arg-type]
                      seeder=None, clock=lambda: float(NOW), kick=lambda: None)
    view = SessionView(session=None, card=None, counts=None, going=(), waiting=(), maybe=())  # type: ignore[arg-type]
    assert await chat.show(SurfaceRef("session", 1), view) is ShowOutcome.FAILED
    assert await chat.notify(ActorRef("fluxer", USER), Notice("session_promoted", session_id=1)) is Delivery.UNDELIVERABLE
    assert rest.sent == []
