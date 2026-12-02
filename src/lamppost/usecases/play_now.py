# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Play-now calls as a core use case: the cooldown per scope, whether the call offers a wake, and which one mention a
post may make. The post itself is the adapter's: `show` sends the message, stores its row and mirrors a home call, so
the message ids stay in the adapter's state.

The caller holds the card's lock. The cooldown check and the posts happen under it, so two presses cannot both post.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lamppost.domain import cards, play_now
from lamppost.domain.cards import Card
from lamppost.domain.locks import CardLocks
from lamppost.domain.play_now import PlayNow
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.domain.scope import Scope
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Done, Outcome, PlaceRef, Refused, RoleRef, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import PlayNowCall, View

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlayNowTarget:
    """One place a press posts to: the channel, the community it belongs to, and whether a home call is mirrored there."""
    place: PlaceRef
    community: PlaceRef
    mirrored: bool = False


class PlayNowSink(Protocol):
    """Shows one play-now call on a target. Returns OK when the post and its stored row are both made."""

    name: str

    async def show(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        ...


@dataclass(frozen=True)
class PlayNowDeps:
    db: Database
    clock: Callable[[], float]
    chat: PlayNowSink
    cooldown_seconds: int
    expiry_seconds: int


class PlayNowUpdater(Protocol):
    """Edits an expiring call's message and its mirrors. Returns OK when the edit was attempted; the adapter logs its
    own failed edit, so the expiry is never undone by a chat failure."""

    name: str

    async def update(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        ...


@dataclass(frozen=True)
class PlayNowEndDeps:
    """What expiry needs. `count_playing` reads the "me too" reactors (adapter, before the lock); it returns None when
    the count cannot be read. `reactions_locked` names the reaction targets of the rows that expired, and runs under
    the card lock, before the mirror rows can be deleted. `clear_after_lock` removes those reactions after the lock is
    released."""
    db: Database
    clock: Callable[[], float]
    chat: PlayNowUpdater
    locks: CardLocks
    count_playing: Callable[[PlayNow], Awaitable[int | None]]
    reactions_locked: Callable[[Sequence[PlayNow]], Awaitable[list[Any]]]
    clear_after_lock: Callable[[list[Any]], Awaitable[None]]


def mention_role(adapter: str, scope: Scope, community: str | None) -> RoleRef | None:
    """The one mention a play-now post may make: the scope's own follow role, and only when that role belongs to the
    target's community. Any other case mentions nobody, so this returns None."""
    role = scope.role
    if role is None or community is None or role.guild_id != community:
        return None
    return RoleRef(adapter, role.role_id)


async def press_play_now(deps: PlayNowDeps, *, actor: ActorRef, card: Card, scope: Scope, status: CardStatus | None,
                         targets: Sequence[PlayNowTarget]) -> Outcome:
    """Shows one call on each target, under the caller's lock. Refused("cooling") when the scope's newest call is inside
    the cooldown, Refused("failed") when no target showed, Refused("not_live") on a card that is not live. Done when at
    least one target showed. A failed target does not stop the others."""
    if card.state != "live":
        return Refused("not_live")
    now = int(deps.clock())
    last = await deps.db.run(lambda c: play_now.latest_for_scope(c, card.id, scope.sub_id))
    if last is not None and now - last.created_at < deps.cooldown_seconds:
        return Refused("cooling")
    offers_wake = status is not None and status.kind is StatusKind.ASLEEP
    surface = SurfaceRef("play_now", card.id, scope.sub_id)
    shown = False
    for target in targets:
        view = PlayNowCall(card=card, status=status, offers_wake=offers_wake, state="live", playing_count=1,
                           expires_at=now + deps.expiry_seconds, created_at=now,
                           mention_role=mention_role(deps.chat.name, scope, target.community.id),
                           presser=actor, target=target.place, community=target.community, mirrored=target.mirrored)
        if await deps.chat.show(surface, view) is ShowOutcome.OK:
            shown = True
    return Done() if shown else Refused("failed")


def _ended_view(card: Card, pn: PlayNow, *, adapter: str, playing: int | None) -> PlayNowCall:
    return PlayNowCall(card=card, status=None, offers_wake=pn.offers_wake, state="expired", playing_count=playing,
                       expires_at=pn.expires_at, created_at=pn.created_at, mention_role=None,
                       presser=ActorRef(adapter, pn.presser_id), target=PlaceRef(adapter, pn.channel_id),
                       community=PlaceRef(adapter, pn.guild_id), mirrored=False, play_now_id=pn.id)


async def end_play_now_locked(deps: PlayNowEndDeps, rows: Sequence[PlayNow],
                              counts: Mapping[int, int]) -> list[PlayNow]:
    """Expires each row that is still live, and shows each expired call through `update`, with the count from `counts`
    (read before the lock, so no reactor read happens here). Returns the rows this call expired. A row is expired by one
    compare-and-set, so a row another caller expired is skipped. The caller holds the card's lock. A failure on one row
    is logged, and the others still end."""
    ended: list[PlayNow] = []
    for pn in rows:
        try:
            if not await deps.db.run(lambda c, row_id=pn.id: play_now.expire_if(c, row_id)):
                continue
            ended.append(pn)
            card = await deps.db.run(lambda c, card_id=pn.card_id: cards.get_by_id(c, card_id))
            if card is None:
                continue
            view = _ended_view(card, pn, adapter=deps.chat.name, playing=counts.get(pn.id))
            await deps.chat.update(SurfaceRef("play_now", pn.card_id, pn.scope_sub_id), view)
        except Exception as exc:  # noqa: BLE001 - one row's failure must not stop the others
            log_event(log, "play_now_expire_failed", level=logging.WARNING, card_id=pn.card_id,
                      reason=type(exc).__name__)
    return ended


async def expire_play_now(deps: PlayNowEndDeps) -> None:
    """Ends each live call whose expiry has passed. Each row is ended under its card's lock, and its reactions are
    cleared after that lock is released. A failure on one row is logged, and the other due rows still end."""
    now = int(deps.clock())
    for pn in await deps.db.run(lambda c: play_now.due(c, now)):
        targets: list[Any] = []
        try:
            playing = await deps.count_playing(pn)
            counts = {} if playing is None else {pn.id: playing}
            async with deps.locks.get(pn.card_id):
                ended = await end_play_now_locked(deps, [pn], counts)
                targets = await deps.reactions_locked(ended)
        except Exception as exc:  # noqa: BLE001 - one message's failure must not stop the others
            log_event(log, "play_now_expire_failed", level=logging.WARNING, card_id=pn.card_id,
                      reason=type(exc).__name__)
            targets = []
        await deps.clear_after_lock(targets)
