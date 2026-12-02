# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The session use cases and jobs of the core, driven through `FakeChatAdapter` and a real database. The file imports
nothing from `lamppost_fluxer` or `fluxer_client`: the core must pass these flows without the Fluxer adapter."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from lamppost.domain import cards, session_time, sessions
from lamppost.domain.cards import ManagerRef
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.jobs.session_jobs import SessionJobs
from lamppost.logs import FIELDS_ATTR, OTHER_KEYS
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
ADMIN_TWO = "3006"
USER_IDS = frozenset({PROPOSER, GUEST, THIRD, STRANGER, ADMIN, ADMIN_TWO, "4001", "4002", "4003"})
START = 1_900_000_000
DAY = 86_400
WEEK = 7 * DAY
HOUR = 3600
LENGTH = HOUR
NOW = START - DAY   # the time sessions are proposed at, before any of them starts
ASLEEP = CardStatus(kind=StatusKind.ASLEEP)
READY = CardStatus(kind=StatusKind.READY)
ZONE = ZoneInfo("UTC")


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _actor(user_id: str) -> ActorRef:
    return ActorRef("fake", user_id)


@dataclass
class World:
    db: Any
    chat: FakeChatAdapter
    deps: uc.Deps
    card_id: int
    clock: Clock


async def _world(tmp_path: Path, *, length: int = LENGTH) -> World:
    db = open_test_db(tmp_path / "panel.db")

    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        return card_id

    card_id = await db.run(make)
    chat = FakeChatAdapter(name="fake")
    clock = Clock(NOW)
    deps = uc.Deps(db=db, locks=CardLocks(), chat=chat, admins=Admins(frozenset({_actor(ADMIN), _actor(ADMIN_TWO)})),
                   clock=clock, settings=uc.SessionSettings(length_seconds=length),
                   channel_for=lambda card, scope: CARD_CHANNEL, origins=uc.NoOrigins())
    return World(db, chat, deps, card_id, clock)


def _jobs(world: World, status: CardStatus | None = None) -> SessionJobs:
    return SessionJobs(deps=world.deps, zone=ZONE, status_of=lambda _card_id: status)


async def _propose(world: World, *, proposer: str = PROPOSER, slot: int = START) -> Done | Refused:
    return await uc.propose_session(world.deps, actor=_actor(proposer), card_id=world.card_id, scope_sub_id=None,
                                    slot=slot, channel_id=CARD_CHANNEL, guild_id=GUILD)


async def _stored(world: World, session_id: int) -> sessions.Session | None:
    return await world.db.run(lambda c: sessions.get(c, session_id))


def _surface(session_id: int) -> SurfaceRef:
    return SurfaceRef("session", session_id, None)


def _shows(chat: FakeChatAdapter) -> list[Any]:
    return [call for call in chat.calls if call.method == "show"]


async def _going(world: World, session_id: int, user: str) -> Done | Refused:
    return await uc.set_rsvp(world.deps, actor=_actor(user), session_id=session_id, choice="going", present=True)


# Propose -----------------------------------------------------------------------------------------------------------

async def test_propose_stores_the_session_shows_it_once_and_returns_its_id(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    assert await _propose(world) == Done(1)
    assert len(_shows(world.chat)) == 1
    shown = world.chat.last_view(_surface(1))
    assert isinstance(shown, SessionView)
    assert (shown.provisional, shown.counts.going) == (True, 1)
    assert (await _stored(world, 1)) is not None


async def test_the_proposer_at_three_upcoming_and_a_full_card_at_ten_are_refused(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    for n in range(3):
        assert await _propose(world, slot=START + n * DAY) == Done(n + 1)
    assert await _propose(world, slot=START + 10 * DAY) == Refused("cap_proposer")

    for n, proposer in enumerate(("4001", "4001", "4001", "4002", "4002", "4002", "4003")):
        assert await _propose(world, proposer=proposer, slot=START + (20 + n) * DAY) == Done(n + 4)
    assert await _propose(world, proposer=STRANGER, slot=START + 40 * DAY) == Refused("cap_card")


async def test_a_show_that_fails_leaves_no_session_row(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    world.chat.outcomes[_surface(1)] = ShowOutcome.FAILED
    assert await _propose(world) == Refused("show_failed")
    assert await _stored(world, 1) is None
    assert _surface(1) not in world.chat.shown


async def test_a_non_live_card_is_refused_and_nothing_is_stored(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    await world.db.run(lambda c: cards.set_state(c, world.card_id, "archived", 2))
    assert await _propose(world) == Refused("card_not_live")
    assert await world.db.run(lambda c: sessions.upcoming_for_card(c, world.card_id)) == []
    assert _shows(world.chat) == []


# RSVP --------------------------------------------------------------------------------------------------------------

async def test_three_users_on_a_two_seat_session_give_two_going_and_one_waiting(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    assert await _propose(world) == Done(1)
    assert await uc.set_seats(world.deps, actor=_actor(PROPOSER), session_id=1, seats=2) == Done(1)
    assert await _going(world, 1, GUEST) == Done(1)
    assert await _going(world, 1, THIRD) == Done(1)
    states = await world.db.run(lambda c: sessions.rsvps_of(c, 1))
    assert {user: state for user, (state, _) in states.items()} == {
        PROPOSER: "going", GUEST: "going", THIRD: "waiting"}


async def test_a_going_user_switching_to_no_promotes_the_waiter_with_exactly_one_notice(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    assert await _propose(world) == Done(1)
    assert await uc.set_seats(world.deps, actor=_actor(PROPOSER), session_id=1, seats=2) == Done(1)
    assert await _going(world, 1, GUEST) == Done(1)
    assert await _going(world, 1, THIRD) == Done(1)

    assert await uc.set_rsvp(world.deps, actor=_actor(GUEST), session_id=1, choice="going", present=False) == Done(1)
    assert await uc.set_rsvp(world.deps, actor=_actor(GUEST), session_id=1, choice="no", present=True) == Done(1)

    promoted = [actor.id for actor, _ in world.chat.notices_with("session_promoted")]
    assert promoted == [THIRD]
    states = await world.db.run(lambda c: sessions.rsvps_of(c, 1))
    assert states[THIRD] == ("going", None)


async def test_the_session_view_is_updated_after_each_rsvp_change(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    assert await _propose(world) == Done(1)
    for user, expected in ((GUEST, 2), (THIRD, 3)):
        assert await _going(world, 1, user) == Done(1)
        assert world.chat.last_view(_surface(1)).counts.going == expected
    assert len(world.chat.updates_for(_surface(1))) == 2


# Weekly series -----------------------------------------------------------------------------------------------------

async def test_a_due_weekly_series_shows_exactly_one_occurrence_one_week_later(tmp_path: Path) -> None:
    world = await _world(tmp_path, length=2 * DAY)   # longer than the lead, so the series session is not ended first
    assert await _propose(world) == Done(1)
    assert await uc.set_series(world.deps, actor=_actor(PROPOSER), session_id=1, weekly=True) == Done(1)

    world.clock.now = START + DAY + 1                 # RECURRENCE_LEAD past the start: the occurrence is due
    await _jobs(world).run()
    expected = int(session_time.next_weekly(datetime.fromtimestamp(START, ZONE), tz=ZONE,
                                            now=datetime.fromtimestamp(START + DAY + 1, ZONE)).timestamp())
    assert expected == START + WEEK
    occurrences = [s for s in await world.db.run(sessions.all_upcoming) if s.id != 1]
    assert [s.starts_at for s in occurrences] == [expected]
    assert len(_shows(world.chat)) == 2              # the proposal and the one occurrence

    await _jobs(world).run()
    assert len(_shows(world.chat)) == 2              # a second run shows none


async def test_a_full_card_stops_the_series_with_one_note_to_the_proposer(tmp_path: Path) -> None:
    world = await _world(tmp_path, length=2 * DAY)
    assert await _propose(world) == Done(1)
    assert await uc.set_series(world.deps, actor=_actor(PROPOSER), session_id=1, weekly=True) == Done(1)
    fillers = ("4001", "4001", "4001", "4002", "4002", "4002", "4003", "4003", "4003")
    for n, proposer in enumerate(fillers):
        assert await _propose(world, proposer=proposer, slot=START + (3 + n) * DAY) == Done(n + 2)
    assert len(_shows(world.chat)) == 10

    world.clock.now = START + DAY + 1
    await _jobs(world).run()

    stopped = world.chat.notices_with("session_series_stopped")
    assert [(actor.id, notice.session_id) for actor, notice in stopped] == [(PROPOSER, 1)]
    assert len(_shows(world.chat)) == 10             # no occurrence was shown
    assert (await _stored(world, 1)).recurrence is None


# Heads-up ----------------------------------------------------------------------------------------------------------

async def _manager_and_going(world: World) -> None:
    await world.db.run(lambda c: cards.set_manager(c, world.card_id, ManagerRef("pterodactyl", "srv")))
    assert await _propose(world) == Done(1)
    assert await _going(world, 1, GUEST) == Done(1)


async def test_an_asleep_card_sends_one_heads_up_to_each_admin_and_no_second(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    await _manager_and_going(world)
    world.clock.now = START - HOUR // 2              # 30 minutes before the start

    await _jobs(world, ASLEEP).run()
    heads = world.chat.notices_with("session_headsup")
    assert [actor.id for actor, _ in heads] == [ADMIN, ADMIN_TWO]
    assert all(notice.session_id == 1 and notice.counts["going"] == 2 for _, notice in heads)

    await _jobs(world, ASLEEP).run()
    assert len(world.chat.notices_with("session_headsup")) == 2


async def test_an_awake_card_sends_no_heads_up(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    await _manager_and_going(world)
    world.clock.now = START - HOUR // 2

    await _jobs(world, READY).run()
    assert world.chat.notices_with("session_headsup") == []


# Cancel and move ---------------------------------------------------------------------------------------------------

async def test_only_the_proposer_or_an_admin_can_cancel(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    assert await _propose(world) == Done(1)
    assert await uc.cancel_session(world.deps, actor=_actor(STRANGER), session_id=1) == Refused("not_allowed")
    assert (await _stored(world, 1)).state == "upcoming"
    assert await uc.cancel_session(world.deps, actor=_actor(PROPOSER), session_id=1) == Done(1)
    assert (await _stored(world, 1)).state == "cancelled"

    second = await _propose(world, proposer=GUEST, slot=START + DAY)
    assert second == Done(2)
    assert await uc.cancel_session(world.deps, actor=_actor(ADMIN), session_id=2) == Done(2)


async def test_attendees_hear_a_cancel_and_the_actor_does_not(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    assert await _propose(world) == Done(1)
    assert await _going(world, 1, GUEST) == Done(1)
    assert await uc.cancel_session(world.deps, actor=_actor(PROPOSER), session_id=1) == Done(1)
    told = [actor.id for actor, _ in world.chat.notices_with("session_cancelled")]
    assert told == [GUEST]


async def test_a_move_keeps_the_length_and_clears_the_heads_up(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    await _manager_and_going(world)
    world.clock.now = START - HOUR // 2
    await _jobs(world, ASLEEP).run()
    assert (await _stored(world, 1)).headsup_sent is True

    assert await uc.move_session(world.deps, actor=_actor(PROPOSER), session_id=1, starts_at=START + DAY) == Done(1)
    moved = await _stored(world, 1)
    assert moved.starts_at == START + DAY
    assert moved.ends_at - moved.starts_at == LENGTH
    assert moved.headsup_sent is False
    assert [actor.id for actor, _ in world.chat.notices_with("session_moved")] == [GUEST]


# Logs --------------------------------------------------------------------------------------------------------------

async def test_every_logged_event_in_the_core_flows_carries_allowed_keys_and_no_user_id(
        tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    world = await _world(tmp_path, length=2 * DAY)
    await _manager_and_going(world)                  # proposes 1 with GUEST going
    assert await uc.set_seats(world.deps, actor=_actor(PROPOSER), session_id=1, seats=1) == Done(1)
    assert await uc.set_series(world.deps, actor=_actor(PROPOSER), session_id=1, weekly=True) == Done(1)
    world.clock.now = START - HOUR // 2
    await _jobs(world, ASLEEP).run()                 # the heads-up
    world.clock.now = START + DAY + 1
    await _jobs(world, ASLEEP).run()                 # the series occurrence
    assert await uc.cancel_session(world.deps, actor=_actor(PROPOSER), session_id=1) == Done(1)

    records = [r for r in caplog.records if hasattr(r, FIELDS_ATTR)]
    events = {r.getMessage() for r in records}
    assert {"rsvp_changed", "session_headsup"} <= events   # the check must cover real logged events, not an empty set
    for record in records:
        fields = getattr(record, FIELDS_ATTR)
        assert set(fields) <= OTHER_KEYS, (record.getMessage(), sorted(set(fields) - OTHER_KEYS))
        assert not any(isinstance(value, str) and value in USER_IDS for value in fields.values()), record.getMessage()
