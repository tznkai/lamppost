# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The wake and play-now core use cases, run through the fake chat and a real database. These pin what the adapter
depends on: the one mention rule (`mention_role`), the per-scope cooldown refusal, the offer of a wake, a failed show,
and the wake request's open-once and close notices. The file imports nothing from `lamppost_fluxer` or `fluxer_client`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from tests.binding_util import add_play_now
from lamppost.domain import cards, wake_requests
from lamppost.domain.cards import FollowRole
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.domain.scope import Scope
from lamppost.ports import ActorRef, Done, Notice, PlaceRef, Refused, RoleRef, ShowOutcome, SurfaceRef
from lamppost.usecases import play_now as uc_play_now
from lamppost.usecases import wake as uc_wake
from lamppost.views import PlayNowCall
from tests.dbutil import open_test_db
from tests.fake_chat import FakeChatAdapter

GUILD = "2001"
OTHER_GUILD = "2002"
CHANNEL = "1001"
ROLE = "5001"
PRESSER = "3001"
ADMIN = "3009"
NOW = 1_900_000_000
COOLDOWN = 1800
EXPIRY = 3600


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _scope(role_guild: str | None = GUILD) -> Scope:
    role = None if role_guild is None else FollowRole(guild_id=role_guild, role_id=ROLE)
    return Scope(card_id=1, sub=None, guild_id=GUILD, role=role)


async def _card(tmp_path: Path, name: str):
    db = open_test_db(tmp_path / name)

    def make(conn) -> int:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        cards.set_follow_role(conn, card_id, GUILD, ROLE)
        return card_id

    card_id = await db.run(make)
    card = await db.run(lambda c: cards.get_by_id(c, card_id))
    return db, card


def _target(place: str = CHANNEL, community: str = GUILD, mirrored: bool = False) -> uc_play_now.PlayNowTarget:
    return uc_play_now.PlayNowTarget(place=PlaceRef("fake", place), community=PlaceRef("fake", community),
                                     mirrored=mirrored)


# The mention decision

def test_the_scope_role_is_mentioned_when_it_belongs_to_the_target_community() -> None:
    assert uc_play_now.mention_role("fake", _scope(GUILD), GUILD) == RoleRef("fake", ROLE)


def test_a_role_from_another_community_is_never_mentioned() -> None:
    assert uc_play_now.mention_role("fake", _scope(OTHER_GUILD), GUILD) is None


def test_a_scope_with_no_role_mentions_nobody() -> None:
    assert uc_play_now.mention_role("fake", _scope(None), GUILD) is None


def test_an_unknown_target_community_mentions_nobody() -> None:
    assert uc_play_now.mention_role("fake", _scope(GUILD), None) is None


# The play-now use case

async def test_a_press_shows_one_call_with_the_scope_role_and_the_wake_offer(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "play_show.db")
    fake = FakeChatAdapter()
    deps = uc_play_now.PlayNowDeps(db=db, clock=Clock(NOW), chat=fake, cooldown_seconds=COOLDOWN,
                                   expiry_seconds=EXPIRY)
    asleep = CardStatus(StatusKind.ASLEEP)
    outcome = await uc_play_now.press_play_now(deps, actor=ActorRef("fake", PRESSER), card=card, scope=_scope(),
                                               status=asleep, targets=[_target(mirrored=True)])
    assert outcome == Done()
    assert len(fake.calls) == 1
    view = fake.last_view(SurfaceRef("play_now", card.id, None))
    assert isinstance(view, PlayNowCall)
    assert view.mention_role == RoleRef("fake", ROLE)
    assert view.offers_wake is True
    assert view.mirrored is True
    assert view.expires_at == NOW + EXPIRY
    assert view.presser == ActorRef("fake", PRESSER)
    db.close()


async def test_a_press_inside_the_scope_cooldown_is_refused_and_posts_nothing(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "play_cool.db")
    await db.run(lambda c: add_play_now(c, card_id=card.id, guild_id=GUILD, channel_id=CHANNEL, message_id="9001",
                                        presser_id=PRESSER, offers_wake=False, now=NOW - 10,
                                        expires_at=NOW + EXPIRY))
    fake = FakeChatAdapter()
    deps = uc_play_now.PlayNowDeps(db=db, clock=Clock(NOW), chat=fake, cooldown_seconds=COOLDOWN,
                                   expiry_seconds=EXPIRY)
    outcome = await uc_play_now.press_play_now(deps, actor=ActorRef("fake", PRESSER), card=card, scope=_scope(),
                                               status=None, targets=[_target()])
    assert outcome == Refused("cooling")
    assert fake.calls == []
    db.close()


async def test_a_press_after_the_cooldown_posts_again(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "play_after.db")
    await db.run(lambda c: add_play_now(c, card_id=card.id, guild_id=GUILD, channel_id=CHANNEL, message_id="9001",
                                        presser_id=PRESSER, offers_wake=False, now=NOW - COOLDOWN,
                                        expires_at=NOW + EXPIRY))
    fake = FakeChatAdapter()
    deps = uc_play_now.PlayNowDeps(db=db, clock=Clock(NOW), chat=fake, cooldown_seconds=COOLDOWN,
                                   expiry_seconds=EXPIRY)
    outcome = await uc_play_now.press_play_now(deps, actor=ActorRef("fake", PRESSER), card=card, scope=_scope(),
                                               status=None, targets=[_target()])
    assert outcome == Done()
    assert len(fake.calls) == 1
    db.close()


@dataclass
class _FailingSink:
    """A play-now sink whose every post fails, and which records each target it is asked to show."""
    name: str = "fake"
    shown: list[PlayNowCall] = field(default_factory=list)

    async def show(self, surface: SurfaceRef, view: object) -> ShowOutcome:
        assert isinstance(view, PlayNowCall)
        self.shown.append(view)
        return ShowOutcome.FAILED


async def test_a_press_whose_every_target_fails_is_refused_as_failed(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "play_fail.db")
    sink = _FailingSink()
    deps = uc_play_now.PlayNowDeps(db=db, clock=Clock(NOW), chat=sink, cooldown_seconds=COOLDOWN,
                                   expiry_seconds=EXPIRY)
    outcome = await uc_play_now.press_play_now(deps, actor=ActorRef("fake", PRESSER), card=card, scope=_scope(),
                                               status=None, targets=[_target(), _target("1002")])
    assert outcome == Refused("failed")
    assert [view.target.id for view in sink.shown] == [CHANNEL, "1002"]   # the second target is tried too
    db.close()


# The wake use case

async def test_a_press_on_an_asleep_wake_capable_card_opens_one_request_per_requester(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "wake_open.db")
    fake = FakeChatAdapter()
    deps = uc_wake.WakeDeps(db=db, clock=Clock(NOW), chat=fake)
    asleep = CardStatus(StatusKind.ASLEEP)
    first = await uc_wake.press_wake(deps, actor=ActorRef("fake", PRESSER), card_id=card.id, wake_capable=True,
                                     status=asleep)
    again = await uc_wake.press_wake(deps, actor=ActorRef("fake", PRESSER), card_id=card.id, wake_capable=True,
                                     status=asleep)
    assert first == Done()
    assert again == Refused("repeat")
    assert await db.run(lambda c: wake_requests.open_requesters(c, card.id)) == [PRESSER]
    db.close()


async def test_a_press_on_a_card_that_cannot_be_woken_opens_nothing(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "wake_no.db")
    deps = uc_wake.WakeDeps(db=db, clock=Clock(NOW), chat=FakeChatAdapter())
    not_capable = await uc_wake.press_wake(deps, actor=ActorRef("fake", PRESSER), card_id=card.id,
                                           wake_capable=False, status=CardStatus(StatusKind.ASLEEP))
    not_asleep = await uc_wake.press_wake(deps, actor=ActorRef("fake", PRESSER), card_id=card.id,
                                          wake_capable=True, status=CardStatus(StatusKind.READY))
    assert not_capable == Refused("not_wakeable")
    assert not_asleep == Refused("not_wakeable")
    assert await db.run(lambda c: wake_requests.open_requesters(c, card.id)) == []
    db.close()


async def test_closing_as_ready_tells_each_requester_once_and_a_second_close_tells_nobody(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "wake_close.db")
    fake = FakeChatAdapter()
    deps = uc_wake.WakeDeps(db=db, clock=Clock(NOW), chat=fake)
    asleep = CardStatus(StatusKind.ASLEEP)
    await uc_wake.press_wake(deps, actor=ActorRef("fake", PRESSER), card_id=card.id, wake_capable=True, status=asleep)
    closed = await uc_wake.close_requests(deps, card_id=card.id, status="ready")
    again = await uc_wake.close_requests(deps, card_id=card.id, status="ready")
    assert closed == 1
    assert again == 0
    assert fake.notices == [(ActorRef("fake", PRESSER), Notice("wake_ready", card_id=card.id))]
    db.close()
