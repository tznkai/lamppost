# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scopes, chat-neutral: the unit that owns play-now calls, sessions and polls. Home (sub None) or one local/both
subscription.

`resolve_scope` turns a surface's facts into a scope, read again inside the caller's transaction, so a mode changed
since the press was filtered wins. A surface outside the games community with no scope of its own (a redirect copy,
or a far card or play-now post) resolves to `ELSEWHERE`, which keeps the redirect behaviour (a DM that points at the
card). The Fluxer adapter (`lamppost_fluxer.scope`) reads the press surface and resolves the channel.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from lamppost.domain import cards, subscriptions
from lamppost.domain.cards import Card, FollowRole
from lamppost.domain.subscriptions import Subscription


@dataclass(frozen=True)
class Scope:
    card_id: int
    sub: Subscription | None        # None = home
    guild_id: str | None            # the scope's community; home: the games community (may be unknown)
    role: FollowRole | None         # card.follow_role for home; the subscription's stored role otherwise

    @property
    def sub_id(self) -> int | None:
        return None if self.sub is None else self.sub.id


class Elsewhere:
    """The press is on a surface outside the games community with no scope of its own (a redirect copy, or a far card
    or play-now post): today's *_ELSEWHERE behaviour."""


ELSEWHERE = Elsewhere()


def home_scope(card: Card, games_guild_id: str | None) -> Scope:
    return Scope(card_id=card.id, sub=None, guild_id=games_guild_id, role=card.follow_role)


def scope_for_sub(conn: sqlite3.Connection, card: Card, sub: Subscription) -> Scope:
    return Scope(card_id=card.id, sub=sub, guild_id=sub.guild_id, role=cards.get_subscription_role(conn, sub.id))



def resolve_scope(conn: sqlite3.Connection, card: Card, *, home_community: bool, sub_id: int | None,
                  games_guild_id: str | None) -> Scope | Elsewhere:
    """A card message, a play-now post or a home copy in the games community is the home scope. A far card, play-now
    post or redirect copy is ELSEWHERE, and so is a far copy whose subscription is not a scope. A far copy in local or
    both is its subscription's scope. The subscription is read here, inside the caller's transaction, so a mode changed
    since the press was filtered wins."""
    if sub_id is None:
        return home_scope(card, games_guild_id) if home_community else ELSEWHERE
    sub = subscriptions.get_by_id(conn, sub_id)
    if sub is not None and sub.is_scope:
        return scope_for_sub(conn, card, sub)
    if home_community:
        return home_scope(card, games_guild_id)
    return ELSEWHERE


def scope_of(conn: sqlite3.Connection, card: Card, sub_id: int | None) -> Scope | None:
    """The scope that owns a session, poll or play-now post, read inside the caller's transaction: home for None. None
    when the subscription is gone, paused or no longer local or both, so its copy no longer runs its own objects."""
    if sub_id is None:
        return home_scope(card, None)
    sub = subscriptions.get_by_id(conn, sub_id)
    if sub is None or sub.paused or not sub.is_scope:
        return None
    return scope_for_sub(conn, card, sub)
