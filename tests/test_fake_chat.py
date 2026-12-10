# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The in-memory chat adapter: it records calls, returns canned outcomes and answers the helpers."""

from __future__ import annotations

import inspect

import pytest

from lamppost.domain.cards import Card
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.ports import (
    ActorRef,
    Delivery,
    FollowersUnavailable,
    Notice,
    PlaceRef,
    RoleRef,
    ShowOutcome,
    SurfaceRef,
)
from lamppost.usecases.polls import Closed, FollowRoute
from lamppost.views import Board, ServerCard
from tests.fake_chat import Call, FakeChatAdapter


def _card(card_id: int = 1) -> Card:
    return Card(
        id=card_id, slug=f"card-{card_id}", title="Server", description=None, how_to_join=None,
        first_time=None, sort_order=card_id, show_details=(), state="live", created_by="1001",
    )


def _server_view(card_id: int = 1) -> ServerCard:
    return ServerCard(
        card=_card(card_id), status=None, next_action=None, requested=0, next_session=None,
        scope_sub_id=None, as_of=100,
    )


HOME = SurfaceRef("server", 1)
COPY = SurfaceRef("copy", 1, scope_sub_id=4)
BOARD = SurfaceRef("board", 1)


def test_the_fake_implements_every_port_method():
    names = ("before_tick", "after_publish", "show", "update", "retire", "notify", "followers", "announce", "closed",
             "reminder_text")
    for name in ("due", *names):
        assert hasattr(FakeChatAdapter, name), name
    for name in names:
        assert inspect.iscoroutinefunction(getattr(FakeChatAdapter, name)), name


def test_due_is_none_and_the_name_is_set():
    chat = FakeChatAdapter()
    assert chat.due is None
    assert isinstance(chat.name, str) and chat.name


async def test_update_records_the_call_and_the_surface_view():
    chat = FakeChatAdapter()
    view = _server_view()
    outcome = await chat.update(HOME, view)
    assert outcome is ShowOutcome.OK
    assert chat.calls == [Call("update", HOME, view)]
    assert chat.shown == {HOME: view}


async def test_show_records_the_call_and_replaces_the_shown_view():
    chat = FakeChatAdapter()
    first, second = _server_view(), _server_view(card_id=2)
    await chat.show(HOME, first)
    await chat.show(HOME, second)
    assert [c.method for c in chat.calls] == ["show", "show"]
    assert chat.shown[HOME] is second


async def test_canned_outcome_applies_to_the_next_call_on_that_surface_only():
    chat = FakeChatAdapter()
    chat.outcomes[COPY] = ShowOutcome.FORBIDDEN
    assert await chat.update(COPY, _server_view()) is ShowOutcome.FORBIDDEN
    assert await chat.update(COPY, _server_view()) is ShowOutcome.OK
    assert await chat.update(HOME, _server_view()) is ShowOutcome.OK


async def test_a_gone_outcome_is_returned_and_the_view_is_not_kept():
    chat = FakeChatAdapter()
    await chat.update(COPY, _server_view())
    chat.outcomes[COPY] = ShowOutcome.GONE
    assert await chat.update(COPY, _server_view()) is ShowOutcome.GONE
    assert COPY not in chat.shown


@pytest.mark.parametrize("outcome", [ShowOutcome.FORBIDDEN, ShowOutcome.FAILED])
async def test_a_forbidden_or_failed_update_keeps_the_previous_view(outcome: ShowOutcome):
    chat = FakeChatAdapter()
    first, second = _server_view(), _server_view(card_id=2)
    await chat.update(COPY, first)
    chat.outcomes[COPY] = outcome
    assert await chat.update(COPY, second) is outcome
    assert chat.last_view(COPY) is first
    assert chat.updates_for(COPY) == [first, second]


@pytest.mark.parametrize("outcome", [ShowOutcome.FORBIDDEN, ShowOutcome.FAILED])
async def test_a_forbidden_or_failed_retire_keeps_the_shown_view(outcome: ShowOutcome):
    chat = FakeChatAdapter()
    view = _server_view()
    await chat.update(HOME, view)
    chat.outcomes[HOME] = outcome
    assert await chat.retire(HOME) is outcome
    assert chat.last_view(HOME) is view


@pytest.mark.parametrize("outcome", [ShowOutcome.OK, ShowOutcome.GONE])
async def test_retire_forgets_the_shown_view_on_ok_or_gone(outcome: ShowOutcome):
    chat = FakeChatAdapter()
    await chat.update(HOME, _server_view())
    chat.outcomes[HOME] = outcome
    assert await chat.retire(HOME) is outcome
    assert HOME not in chat.shown
    assert chat.calls[-1] == Call("retire", HOME, None)


async def test_updates_for_lists_only_the_updates_of_that_surface():
    chat = FakeChatAdapter()
    first, second = _server_view(), _server_view(card_id=2)
    await chat.update(HOME, first)
    await chat.show(HOME, first)
    await chat.update(COPY, second)
    await chat.update(HOME, second)
    assert chat.updates_for(HOME) == [first, second]
    assert chat.updates_for(COPY) == [second]
    assert chat.updates_for(BOARD) == []


async def test_last_view_is_the_latest_view_or_none():
    chat = FakeChatAdapter()
    assert chat.last_view(HOME) is None
    view = Board(entries=(), requested={}, as_of=5)
    await chat.update(BOARD, view)
    assert chat.last_view(BOARD) is view
    assert chat.last_view(HOME) is None


async def test_notify_records_the_actor_and_the_notice():
    chat = FakeChatAdapter()
    admin = ActorRef("fluxer", "1001")
    notice = Notice("probe_alert", card_id=1)
    assert await chat.notify(admin, notice) is Delivery.DELIVERED
    assert chat.notices == [(admin, notice)]
    assert chat.calls[-1] == Call("notify", None, notice)


async def test_notices_with_filters_by_reason_key():
    chat = FakeChatAdapter()
    a, b = ActorRef("fluxer", "1001"), ActorRef("fluxer", "1002")
    alert = Notice("probe_alert", card_id=1)
    paused = Notice("copy_paused", card_id=1, sub_id=4)
    await chat.notify(a, alert)
    await chat.notify(b, alert)
    await chat.notify(a, paused)
    assert chat.notices_with("probe_alert") == [(a, alert), (b, alert)]
    assert chat.notices_with("copy_paused") == [(a, paused)]
    assert chat.notices_with("missing") == []


async def test_followers_returns_the_configured_holders_per_route_and_records_the_routes():
    chat = FakeChatAdapter()
    chat.followers_by_key = {None: ["1001", "1002"], 7: ["1003"]}
    own = FollowRoute(None, PlaceRef("fluxer", "9"), RoleRef("fluxer", "8"))
    far = FollowRoute(7, PlaceRef("fluxer", "6"), RoleRef("fluxer", "5"))
    other = FollowRoute(12, PlaceRef("fluxer", "4"), RoleRef("fluxer", "3"))
    got = await chat.followers([own, far, other])
    assert got == {None: ["1001", "1002"], 7: ["1003"], 12: []}
    assert chat.calls[-1] == Call("followers", None, (own, far, other))


async def test_followers_raises_the_configured_reason_when_the_own_list_is_unavailable():
    chat = FakeChatAdapter()
    chat.followers_unavailable = "MembersUnavailable"
    own = FollowRoute(None, PlaceRef("fluxer", "9"), RoleRef("fluxer", "8"))
    with pytest.raises(FollowersUnavailable) as raised:
        await chat.followers([own])
    assert raised.value.reason == "MembersUnavailable"


async def test_an_undeliverable_dm_is_recorded_and_a_backed_off_dm_is_skipped_unsent():
    clock = [1000.0]
    backoff = DmBackoff(600, clock=lambda: clock[0])
    chat = FakeChatAdapter(backoff=backoff)
    chat.undeliverable = {"1001"}
    notice = Notice("poll_ballot", poll_id=3)
    assert await chat.notify(ActorRef("fake", "1001"), notice) is Delivery.UNDELIVERABLE
    assert backoff.blocked(ActorRef("fake", "1001"))
    assert await chat.notify(ActorRef("fake", "1001"), notice) is Delivery.UNDELIVERABLE
    assert chat.notices == [(ActorRef("fake", "1001"), notice)]   # the second attempt was skipped, not sent
    assert chat.skipped == [(ActorRef("fake", "1001"), notice)]


async def test_closed_and_reminder_text_are_recorded_for_the_poll_port():
    chat = FakeChatAdapter()
    closed = Closed(poll_id=3, card_id=1, outcome="winner")
    await chat.closed(closed)
    assert chat.closed_events == [closed]
    assert await chat.reminder_text(3, "1001") == "reminder for poll 3"


async def test_before_tick_and_after_publish_record_their_ids():
    chat = FakeChatAdapter()
    await chat.before_tick([_card(1), _card(2)])
    await chat.after_publish(7)
    assert chat.ticks == [[1, 2]]
    assert chat.published == [7]
    assert chat.calls == [Call("before_tick", None, (1, 2)), Call("after_publish", None, 7)]


async def test_announce_records_the_place_and_the_notice():
    chat = FakeChatAdapter()
    place = PlaceRef("fluxer", "9")
    notice = Notice("copy_channel_gone", card_id=1, sub_id=4)
    assert await chat.announce(place, notice) is Delivery.DELIVERED
    assert chat.announced == [(place, notice)]


async def test_a_bypass_notice_reaches_a_blocked_actor_and_its_delivery_clears_the_backoff():
    """As `notify.dm_user`: a bypass reason is sent while the actor is in backoff, and its success clears the block."""
    clock = [1000.0]
    backoff = DmBackoff(600, clock=lambda: clock[0])
    chat = FakeChatAdapter(backoff=backoff)
    actor = ActorRef("fake", "1001")
    backoff.failed(actor)
    wake = Notice("wake_ready", card_id=1)
    assert await chat.notify(actor, wake) is Delivery.DELIVERED
    assert chat.notices == [(actor, wake)]
    assert chat.skipped == []
    assert not backoff.blocked(actor)


async def test_a_non_bypass_notice_is_skipped_for_a_blocked_actor_and_leaves_the_block():
    clock = [1000.0]
    backoff = DmBackoff(600, clock=lambda: clock[0])
    chat = FakeChatAdapter(backoff=backoff)
    actor = ActorRef("fake", "1001")
    backoff.failed(actor)
    ballot = Notice("poll_ballot", poll_id=3)
    assert await chat.notify(actor, ballot) is Delivery.UNDELIVERABLE
    assert chat.notices == []
    assert chat.skipped == [(actor, ballot)]
    assert backoff.blocked(actor)


async def test_a_failed_bypass_notice_starts_the_backoff_and_is_recorded_as_attempted():
    clock = [1000.0]
    backoff = DmBackoff(600, clock=lambda: clock[0])
    chat = FakeChatAdapter(backoff=backoff)
    chat.undeliverable = {"1001"}
    actor = ActorRef("fake", "1001")
    wake = Notice("wake_expired", card_id=1)
    assert await chat.notify(actor, wake) is Delivery.UNDELIVERABLE
    assert chat.notices == [(actor, wake)]
    assert backoff.blocked(actor)
    assert await chat.notify(actor, Notice("poll_ballot", poll_id=3)) is Delivery.UNDELIVERABLE
    assert chat.skipped == [(actor, Notice("poll_ballot", poll_id=3))]

