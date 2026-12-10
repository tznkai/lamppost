# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The follow intent as a core use case: which role a bell press toggles, and where. The role change itself (the
allowlist, the hierarchy and the role calls) is the adapter's `follow_roles.toggle_follow`, the only code that changes a
role. The caller holds the card's lock across this decision and that toggle.
"""

from __future__ import annotations

from dataclasses import dataclass

from lamppost.domain import cards
from lamppost.domain.scope import Elsewhere, Scope
from lamppost.ports import ActorRef, Done, Outcome, PlaceRef, Refused, RoleRef
from lamppost.store.db import Database


@dataclass(frozen=True)
class FollowIntent:
    """The role a press toggles and the community it is toggled in."""
    role: RoleRef
    place: PlaceRef


@dataclass(frozen=True)
class FollowIntentDeps:
    db: Database


async def toggle_follow(deps: FollowIntentDeps, *, actor: ActorRef, card_id: int,
                        scope: Scope | Elsewhere) -> Outcome:
    """Decides the follow intent of one press. The decision does not depend on who presses, so `actor` only names the
    adapter whose refs are returned. Refused("elsewhere") for a press outside the games community with no scope of its
    own, Refused("not_live") for a card that is not live, Refused("no_guild") when the scope's community is unknown,
    and Refused("no_role") when no role applies. A subscription's press uses only its own role, never the card's. A home
    press uses the card's follow role. Done carries the FollowIntent."""
    if isinstance(scope, Elsewhere):
        return Refused("elsewhere")

    def decide(conn) -> Outcome:
        card = cards.get_by_id(conn, card_id)
        if card is None or card.state != "live":
            return Refused("not_live")
        if scope.guild_id is None:
            return Refused("no_guild")
        if scope.sub is not None:
            role = cards.get_subscription_role(conn, scope.sub.id)
        else:
            role = cards.get_follow_role(conn, card_id)
        if role is None:
            return Refused("no_role")
        return Done(detail=FollowIntent(RoleRef(actor.adapter, role.role_id), PlaceRef(actor.adapter, scope.guild_id)))

    return await deps.db.run(decide)
