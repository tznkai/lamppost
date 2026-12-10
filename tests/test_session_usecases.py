# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chat-neutral session use cases, driven through `FakeChatAdapter` and a real database, plus the reason-to-reply
maps the adapter keeps. Nothing here imports the Fluxer adapter except those two maps."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from lamppost.domain import cards, sessions
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.ports import ActorRef, Done, Refused, ShowOutcome, SurfaceRef
from lamppost.usecases import sessions as uc
from lamppost.views import SessionView
from tests.dbutil import open_test_db
from tests.fake_chat import FakeChatAdapter

CARD_CHANNEL = "1001"
GUILD = "2001"
PROPOSER = "3001"
GUEST = "3002"
THIRD = "3003"
STRANGER = "3004"
ADMIN = "3005"
START = 1_900_000_000
LENGTH = 3600
NOW = START - 86_400


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _actor(user_id: str) -> ActorRef:
    return ActorRef("fake", user_id)


async def _world(tmp_path: Path) -> tuple[Any, FakeChatAdapter, uc.Deps, int]:
    db = open_test_db(tmp_path / "panel.db")

    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        return card_id

    card_id = await db.run(make)
    chat = FakeChatAdapter(name="fake")
    deps = uc.Deps(db=db, locks=CardLocks(), chat=chat, admins=Admins(frozenset({_actor(ADMIN)})),
                   clock=Clock(NOW), settings=uc.SessionSettings(length_seconds=LENGTH),
                   channel_for=lambda card, scope: CARD_CHANNEL, origins=uc.NoOrigins())
    return db, chat, deps, card_id


async def _propose(deps: uc.Deps, card_id: int, *, proposer: str = PROPOSER, slot: int = START,
                   maybe: tuple[str, ...] = ()) -> Done | Refused:
    return await uc.propose_session(deps, actor=_actor(proposer), card_id=card_id, scope_sub_id=None, slot=slot,
                                    channel_id=CARD_CHANNEL, guild_id=GUILD, maybe=maybe)


async def _stored(db: Any, session_id: int) -> sessions.Session | None:
    return await db.run(lambda c: sessions.get(c, session_id))


async def test_propose_stores_the_session_shows_it_once_and_returns_its_id(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    result = await _propose(deps, card_id)
    assert result == Done(1)
    shown = chat.shown[SurfaceRef("session", 1, None)]
    assert isinstance(shown, SessionView)
    assert shown.provisional is True
    assert shown.counts.going == 1
    assert (await _stored(db, 1)) is not None


async def test_propose_refuses_a_card_that_is_not_live(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    await db.run(lambda c: cards.set_state(c, card_id, "archived", 2))
    assert await _propose(deps, card_id) == Refused("card_not_live")
    assert await db.run(lambda c: sessions.upcoming_for_card(c, card_id)) == []


async def test_propose_refuses_a_proposer_at_three_upcoming_and_a_full_card_at_ten(tmp_path: Path) -> None:
    db, _chat, deps, card_id = await _world(tmp_path)
    for n in range(3):
        assert await _propose(deps, card_id, slot=START + n * LENGTH * 2) == Done(n + 1)
    assert await _propose(deps, card_id, slot=START + 20 * LENGTH) == Refused("cap_proposer")

    for n in range(7):
        assert await _propose(deps, card_id, proposer=f"4{n:03d}", slot=START + (10 + n) * LENGTH * 2) == Done(n + 4)
    assert await _propose(deps, card_id, proposer=STRANGER, slot=START + 40 * LENGTH) == Refused("cap_card")


async def test_a_show_that_fails_leaves_no_session_row(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    chat.outcomes[SurfaceRef("session", 1, None)] = ShowOutcome.FAILED
    assert await _propose(deps, card_id) == Refused("show_failed")
    assert await _stored(db, 1) is None
    assert SurfaceRef("session", 1, None) not in chat.shown


async def test_cancel_is_allowed_for_the_proposer_and_an_admin_only(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    assert await uc.cancel_session(deps, actor=_actor(STRANGER), session_id=1) == Refused("not_allowed")
    assert (await _stored(db, 1)).state == "upcoming"

    assert await uc.cancel_session(deps, actor=_actor(ADMIN), session_id=1) == Done(1)
    assert (await _stored(db, 1)).state == "cancelled"


async def test_cancel_tells_each_attendee_but_not_the_actor(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    assert await uc.set_rsvp(deps, actor=_actor(GUEST), session_id=1, choice="going", present=True) == Done(1)
    assert await uc.cancel_session(deps, actor=_actor(PROPOSER), session_id=1) == Done(1)
    told = [(actor.id, notice.reason) for actor, notice in chat.notices_with("session_cancelled")]
    assert told == [(GUEST, "session_cancelled")]


async def test_cancel_refuses_a_session_that_already_closed(tmp_path: Path) -> None:
    db, _chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    await db.run(lambda c: sessions.end_if(c, 1, NOW))
    assert await uc.cancel_session(deps, actor=_actor(PROPOSER), session_id=1) == Refused("not_upcoming")


async def test_a_promotion_sends_one_notice_to_the_promoted_user(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    await db.run(lambda c: sessions.set_seats_if(c, 1, 2))
    for user in (GUEST, THIRD):
        assert await uc.set_rsvp(deps, actor=_actor(user), session_id=1, choice="going", present=True) == Done(1)
    waiting = await db.run(lambda c: sessions.rsvps_of(c, 1))
    assert waiting[THIRD] == ("waiting", 1)

    assert await uc.set_rsvp(deps, actor=_actor(GUEST), session_id=1, choice="going", present=False) == Done(1)
    promoted = await db.run(lambda c: sessions.rsvps_of(c, 1))
    assert promoted[THIRD] == ("going", None)
    notices = [actor.id for actor, _ in chat.notices_with("session_promoted")]
    assert notices == [THIRD]


async def test_set_rsvp_updates_the_view_after_each_change(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    assert await uc.set_rsvp(deps, actor=_actor(GUEST), session_id=1, choice="maybe", present=True) == Done(1)
    assert await uc.set_rsvp(deps, actor=_actor(GUEST), session_id=1, choice="maybe", present=False) == Done(1)
    views = chat.updates_for(SurfaceRef("session", 1, None))
    assert [view.counts.maybe for view in views] == [1, 0]


async def test_set_rsvp_refuses_a_closed_session(tmp_path: Path) -> None:
    db, _chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    await db.run(lambda c: sessions.end_if(c, 1, NOW))
    assert await uc.set_rsvp(deps, actor=_actor(GUEST), session_id=1, choice="going", present=True) == Refused(
        "not_upcoming")


async def test_move_keeps_the_length_and_tells_each_attendee(tmp_path: Path) -> None:
    db, chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    assert await uc.set_rsvp(deps, actor=_actor(GUEST), session_id=1, choice="going", present=True) == Done(1)
    moved = await uc.move_session(deps, actor=_actor(PROPOSER), session_id=1, starts_at=START + 7200)
    assert moved == Done(1)
    stored = await _stored(db, 1)
    assert (stored.starts_at, stored.ends_at) == (START + 7200, START + 7200 + LENGTH)
    assert [actor.id for actor, _ in chat.notices_with("session_moved")] == [GUEST]


async def test_series_is_set_by_the_proposer_and_refused_to_a_stranger(tmp_path: Path) -> None:
    db, _chat, deps, card_id = await _world(tmp_path)
    assert await _propose(deps, card_id) == Done(1)
    assert await uc.set_series(deps, actor=_actor(STRANGER), session_id=1, weekly=True) == Refused("not_allowed")
    assert await uc.set_series(deps, actor=_actor(PROPOSER), session_id=1, weekly=True) == Done(1)
    assert (await _stored(db, 1)).recurrence == "weekly"


async def test_the_card_lock_is_held_for_the_whole_propose(tmp_path: Path) -> None:
    db, _chat, deps, card_id = await _world(tmp_path)
    async with deps.locks.get(card_id):
        task = asyncio.create_task(_propose(deps, card_id))
        await asyncio.sleep(0)
        assert not task.done()
    assert await task == Done(1)


def test_a_store_refusal_reason_maps_to_the_cap_text_and_the_post_failure_text() -> None:
    from lamppost_fluxer import text
    from lamppost_fluxer.session_flow import published_for_refusal

    capped = published_for_refusal(Refused("cap_proposer"), "Mc")
    assert capped.reply == text.SESSION_CAP["proposer"].format(card="Mc")
    assert capped.cap == "proposer"
    assert published_for_refusal(Refused("scope_gone"), "Mc").reply == text.SESSION_SCOPE_GONE
    for reason in ("card_not_live", "target_changed", "show_failed", "store_failed"):
        assert published_for_refusal(Refused(reason), "Mc").reply == text.SESSION_POST_FAILED


def test_a_refused_change_maps_to_its_reply_and_logged_outcome() -> None:
    from lamppost_fluxer import text
    from lamppost_fluxer.session_commands import refusal_reply

    assert refusal_reply("not_allowed") == (text.SESSION_NOT_ALLOWED, "not_allowed")
    assert refusal_reply("not_upcoming") == (text.SESSION_NOT_UPCOMING, "not_upcoming")
    assert refusal_reply("some_other") == (text.SESSION_NOT_UPCOMING, "not_upcoming")
