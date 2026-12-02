# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The play-now, wake and follow cases of the core, run through `FakeChatAdapter` and a real database. The file imports
nothing from `lamppost_fluxer` or `fluxer_client`.

The older play-now, wake and follow files already cover the mention rule's pure decision, the cooldown at its exact
length, the expiry and the single-requester close. This file adds the press-level mention cases (no role, and a role
from another community), the cooldown one second short, the wake close for several requesters and every close reason,
and the wake press's own silence (the adapter tells the admins).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.binding_util import add_play_now
from lamppost.domain import cards
from lamppost.domain.cards import FollowRole
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.domain.scope import Scope
from lamppost.ports import ActorRef, Done, PlaceRef, Refused, RoleRef
from lamppost.usecases import play_now as uc_play_now
from lamppost.usecases import wake as uc_wake
from lamppost.views import PlayNowCall
from tests.dbutil import open_test_db
from tests.fake_chat import FakeChatAdapter

PROJECT = Path(__file__).resolve().parent.parent

GUILD = "2001"
OTHER_GUILD = "2002"
CHANNEL = "1001"
OTHER_CHANNEL = "1002"
ROLE = "5001"
PRESSER = "3001"
REQUESTER = "3002"
SECOND_REQUESTER = "3003"
ADMIN = "3009"
NOW = 1_900_000_000
COOLDOWN = 1800
EXPIRY = 3600
ASLEEP = CardStatus(StatusKind.ASLEEP)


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
    return db, await db.run(lambda c: cards.get_by_id(c, card_id))


def _target(place: str = CHANNEL, community: str = GUILD) -> uc_play_now.PlayNowTarget:
    return uc_play_now.PlayNowTarget(place=PlaceRef("fake", place), community=PlaceRef("fake", community))


def _play_now_deps(db, chat: FakeChatAdapter, clock: Clock) -> uc_play_now.PlayNowDeps:
    return uc_play_now.PlayNowDeps(db=db, clock=clock, chat=chat, cooldown_seconds=COOLDOWN, expiry_seconds=EXPIRY)


def _shown_calls(chat: FakeChatAdapter) -> list[PlayNowCall]:
    return [call.payload for call in chat.calls if call.method == "show"]


def test_the_reaction_scenarios_load_no_fluxer_module() -> None:
    code = ("import lamppost.usecases.play_now, lamppost.usecases.wake, lamppost.usecases.follow, tests.fake_chat, sys; "
            "assert not any(m.startswith(('fluxer_client', 'lamppost_fluxer')) for m in sys.modules)")
    subprocess.run([sys.executable, "-c", code], cwd=PROJECT, check=True)


# Play-now ------------------------------------------------------------------------------------------------------------

async def test_a_press_on_a_scope_with_no_follow_role_mentions_nobody(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "pn_no_role.db")
    chat = FakeChatAdapter()
    outcome = await uc_play_now.press_play_now(_play_now_deps(db, chat, Clock(NOW)), actor=ActorRef("fake", PRESSER),
                                               card=card, scope=_scope(role_guild=None), status=ASLEEP,
                                               targets=[_target()])
    assert outcome == Done()
    [view] = _shown_calls(chat)
    assert view.mention_role is None
    db.close()


async def test_a_press_mentions_the_scope_role_only_at_a_target_in_its_own_community(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "pn_community.db")
    chat = FakeChatAdapter()
    outcome = await uc_play_now.press_play_now(
        _play_now_deps(db, chat, Clock(NOW)), actor=ActorRef("fake", PRESSER), card=card, scope=_scope(),
        status=None, targets=[_target(CHANNEL, GUILD), _target(OTHER_CHANNEL, OTHER_GUILD)])
    assert outcome == Done()
    home, elsewhere = _shown_calls(chat)
    assert home.mention_role == RoleRef("fake", ROLE)
    assert elsewhere.mention_role is None
    assert elsewhere.target == PlaceRef("fake", OTHER_CHANNEL)
    db.close()


async def test_a_press_one_second_inside_the_cooldown_is_refused_and_posts_nothing(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "pn_just_inside.db")
    await db.run(lambda c: add_play_now(c, card_id=card.id, guild_id=GUILD, channel_id=CHANNEL, message_id="9001",
                                        presser_id=PRESSER, offers_wake=False, now=NOW - COOLDOWN + 1,
                                        expires_at=NOW + EXPIRY))
    chat = FakeChatAdapter()
    outcome = await uc_play_now.press_play_now(_play_now_deps(db, chat, Clock(NOW)), actor=ActorRef("fake", PRESSER),
                                               card=card, scope=_scope(), status=None, targets=[_target()])
    assert outcome == Refused("cooling")
    assert chat.calls == []
    db.close()


async def test_a_press_on_a_card_that_is_not_live_posts_nothing(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "pn_not_live.db")
    await db.run(lambda c: cards.set_state(c, card.id, "archived", 2))
    archived = await db.run(lambda c: cards.get_by_id(c, card.id))
    chat = FakeChatAdapter()
    outcome = await uc_play_now.press_play_now(_play_now_deps(db, chat, Clock(NOW)), actor=ActorRef("fake", PRESSER),
                                               card=archived, scope=_scope(), status=None, targets=[_target()])
    assert outcome == Refused("not_live")
    assert chat.calls == []
    db.close()


# Wake ----------------------------------------------------------------------------------------------------------------

async def test_a_wake_press_opens_the_request_and_sends_nothing_itself(tmp_path: Path) -> None:
    """The admins' wake DM is the adapter's, decided from this Done. The core sends no notice on a press."""
    db, card = await _card(tmp_path, "wake_press.db")
    chat = FakeChatAdapter()
    outcome = await uc_wake.press_wake(uc_wake.WakeDeps(db=db, clock=Clock(NOW), chat=chat),
                                       actor=ActorRef("fake", PRESSER), card_id=card.id, wake_capable=True,
                                       status=ASLEEP)
    assert outcome == Done()
    assert chat.calls == []
    db.close()


async def test_closing_as_ready_tells_every_requester_once_and_a_second_close_tells_nobody(tmp_path: Path) -> None:
    db, card = await _card(tmp_path, "wake_ready_all.db")
    chat = FakeChatAdapter()
    deps = uc_wake.WakeDeps(db=db, clock=Clock(NOW), chat=chat)
    for requester in (REQUESTER, SECOND_REQUESTER):
        assert await uc_wake.press_wake(deps, actor=ActorRef("fake", requester), card_id=card.id,
                                        wake_capable=True, status=ASLEEP) == Done()
    assert await uc_wake.close_requests(deps, card_id=card.id, status="ready") == 2
    assert sorted(actor.id for actor, _ in chat.notices_with("wake_ready")) == [REQUESTER, SECOND_REQUESTER]
    assert await uc_wake.close_requests(deps, card_id=card.id, status="ready") == 0
    assert len(chat.notices_with("wake_ready")) == 2
    db.close()


@pytest.mark.parametrize(("status", "reason"), [("expired", "wake_expired"), ("cleared", "wake_cleared")])
async def test_each_wake_close_status_sends_its_own_reason(tmp_path: Path, status: str, reason: str) -> None:
    db, card = await _card(tmp_path, f"wake_{status}.db")
    chat = FakeChatAdapter()
    deps = uc_wake.WakeDeps(db=db, clock=Clock(NOW), chat=chat)
    await uc_wake.press_wake(deps, actor=ActorRef("fake", REQUESTER), card_id=card.id, wake_capable=True,
                             status=ASLEEP)
    assert await uc_wake.close_requests(deps, card_id=card.id, status=status) == 1
    assert chat.notices == [(ActorRef("fake", REQUESTER), chat.notices[0][1])]
    assert chat.notices[0][1].reason == reason
    db.close()
