# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An in-memory `ChatAdapter` for core tests. Imports only `lamppost.*` and the standard library.

It records every call, keeps the current view per surface, returns canned outcomes set by a test, and answers a few
helper queries. It never renders text, so a test on it checks decisions, not wording. It implements the poll port too
(the holders of each follow route, the closed notice and the reminder text), so the poll use cases run on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from lamppost.domain.cards import Card
from lamppost.domain.dm_backoff import BYPASS_NOTICES, DmBackoff
from lamppost.ports import (
    ActorRef,
    Delivery,
    FollowersUnavailable,
    Notice,
    PlaceRef,
    ShowOutcome,
    SurfaceRef,
)
from lamppost.usecases.polls import Closed, FollowRoute, Unreadable
from lamppost.views import View


@dataclass(frozen=True)
class Call:
    """One port call in call order. `payload` is what the call carried: the view or the notice, the card ids of a tick,
    the card id of a publish, the follow routes of a followers lookup, or the closed poll. None when there is nothing
    to carry."""

    method: str
    surface: SurfaceRef | None
    payload: object


@dataclass
class FakeChatAdapter:
    name: str = "fake"
    calls: list[Call] = field(default_factory=list)
    shown: dict[SurfaceRef, View] = field(default_factory=dict)
    outcomes: dict[SurfaceRef, ShowOutcome] = field(default_factory=dict)
    notices: list[tuple[ActorRef, Notice]] = field(default_factory=list)
    announced: list[tuple[PlaceRef, Notice]] = field(default_factory=list)
    # The holders of each follow route, by the route's key (None is the scope's own role). A key not listed holds no one.
    followers_by_key: dict[int | None, list[str] | Unreadable] = field(default_factory=dict)
    # A reason key: followers() raises FollowersUnavailable with it, as the real port does when the own list is unread.
    followers_unavailable: str | None = None
    # User ids whose DM fails: notify returns UNDELIVERABLE for them, and the attempt is still recorded in `notices`.
    undeliverable: set[str] = field(default_factory=set)
    # When set, a DM to an actor in backoff is not attempted: notify returns UNDELIVERABLE and records it in `skipped`.
    # A bypass reason (BYPASS_NOTICES) is attempted even in backoff.
    # A failed DM starts the backoff and a delivered one clears it, as the adapter's DM path does.
    backoff: DmBackoff | None = None
    skipped: list[tuple[ActorRef, Notice]] = field(default_factory=list)
    closed_events: list[Closed] = field(default_factory=list)
    ticks: list[list[int]] = field(default_factory=list)
    published: list[int] = field(default_factory=list)

    @property
    def due(self) -> float | None:
        return None

    async def before_tick(self, servers: Sequence[Card]) -> None:
        ids = [card.id for card in servers]
        self.calls.append(Call("before_tick", None, tuple(ids)))
        self.ticks.append(ids)

    async def after_publish(self, card_id: int) -> None:
        self.calls.append(Call("after_publish", None, card_id))
        self.published.append(card_id)

    async def show(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        self.calls.append(Call("show", surface, view))
        return self._apply(surface, view)

    async def update(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        self.calls.append(Call("update", surface, view))
        return self._apply(surface, view)

    async def retire(self, surface: SurfaceRef) -> ShowOutcome:
        self.calls.append(Call("retire", surface, None))
        outcome = self.outcomes.pop(surface, ShowOutcome.OK)
        # A message that is deleted, or already gone, leaves no view. A refused or failed delete leaves it shown.
        if outcome in (ShowOutcome.OK, ShowOutcome.GONE):
            self.shown.pop(surface, None)
        return outcome

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        self.calls.append(Call("notify", None, notice))
        # As `notify.dm_user`: a bypass reason is sent even in backoff, and every attempt moves the backoff.
        bypass = notice.reason in BYPASS_NOTICES
        if self.backoff is not None and not bypass and self.backoff.blocked(actor):
            self.skipped.append((actor, notice))
            return Delivery.UNDELIVERABLE
        self.notices.append((actor, notice))
        if actor.id in self.undeliverable:
            if self.backoff is not None:
                self.backoff.failed(actor)
            return Delivery.UNDELIVERABLE
        if self.backoff is not None:
            self.backoff.succeeded(actor)
        return Delivery.DELIVERED

    async def followers(self, routes: Sequence[FollowRoute]) -> dict[int | None, list[str] | Unreadable]:
        """The poll port's lookup: one entry per route, keyed as the route is. Raises when the scope's own list is
        configured as unavailable."""
        self.calls.append(Call("followers", None, tuple(routes)))
        if self.followers_unavailable is not None:
            raise FollowersUnavailable(self.followers_unavailable)
        return {route.key: self.followers_by_key.get(route.key, []) for route in routes}

    async def announce(self, place: PlaceRef, notice: Notice) -> Delivery:
        self.calls.append(Call("announce", None, notice))
        self.announced.append((place, notice))
        return Delivery.DELIVERED

    async def closed(self, closed: Closed) -> None:
        self.calls.append(Call("closed", None, closed))
        self.closed_events.append(closed)

    async def reminder_text(self, poll_id: int, user_id: str) -> str | None:
        return f"reminder for poll {poll_id}"

    def updates_for(self, surface: SurfaceRef) -> list[View]:
        """The views passed to `update` for this surface, in call order."""
        return [c.payload for c in self.calls if c.method == "update" and c.surface == surface]

    def last_view(self, surface: SurfaceRef) -> View | None:
        """The view the surface currently shows, or None."""
        return self.shown.get(surface)

    def notices_with(self, reason: str) -> list[tuple[ActorRef, Notice]]:
        """Every (actor, notice) pair whose notice carries this reason key."""
        return [(actor, notice) for actor, notice in self.notices if notice.reason == reason]

    def _apply(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        """OK shows the view. GONE forgets it, since the message is gone. FORBIDDEN and FAILED leave the previous view,
        as the real adapter does: its binding and the old message stay in place."""
        outcome = self.outcomes.pop(surface, ShowOutcome.OK)
        if outcome is ShowOutcome.OK:
            self.shown[surface] = view
        elif outcome is ShowOutcome.GONE:
            self.shown.pop(surface, None)
        return outcome
