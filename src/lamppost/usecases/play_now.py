# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Play-now calls as a core use case: the cooldown per scope, whether the call offers a wake, and which one mention a
post may make. The post itself is the adapter's: `show` sends the message, stores its row and mirrors a home call, so
the message ids stay in the adapter's state.

The caller holds the card's lock. The cooldown check and the posts happen under it, so two presses cannot both post.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from lamppost.domain import play_now
from lamppost.domain.cards import Card
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.domain.scope import Scope
from lamppost.ports import ActorRef, Done, Outcome, PlaceRef, Refused, RoleRef, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import PlayNowCall, View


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
