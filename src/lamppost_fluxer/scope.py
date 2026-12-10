# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scope targets and the checked play-now channel, on Fluxer. The scope model is `lamppost.domain.scope`, and its names
are re-exported here so callers keep one import. `resolve_scope` reads the press surface and passes its two facts on.
"""

from __future__ import annotations

import logging
import sqlite3

from fluxer_client.ids import is_snowflake
from fluxer_client.rest import FluxerREST
from lamppost.domain import scope as core_scope
from lamppost.domain.cards import Card
from lamppost.domain.scope import (  # noqa: F401
    ELSEWHERE,
    Elsewhere,
    Scope,
    home_scope,
    scope_for_sub,
    scope_of,
)
from lamppost.logs import log_event
from lamppost_fluxer.config import Config
from lamppost_fluxer.presses import Surface

log = logging.getLogger(__name__)


def resolve_scope(conn: sqlite3.Connection, card: Card, surface: Surface, games_guild_id: str | None
                  ) -> Scope | Elsewhere:
    """The scope a press's surface belongs to; see `lamppost.domain.scope.resolve_scope`."""
    return core_scope.resolve_scope(conn, card, home_community=surface.home_community, sub_id=surface.sub_id,
                                    games_guild_id=games_guild_id)


def scope_target(card: Card, config: Config, scope: Scope) -> str | None:
    """Home: the card's verified play-now channel, else PLAY_NOW_CHANNEL_ID (no REST call). Subscription: its
    local_channel_id, else the copy's own channel."""
    if scope.sub is None:
        own = card.play_now_channel
        if own is not None and own.verified:
            return own.channel_id
        return config.play_now_channel_id
    return scope.sub.local_channel_id or scope.sub.channel_id


async def checked_target(rest: FluxerREST, config: Config, card: Card, scope: Scope, *,
                         failed_event: str = "play_now_failed") -> tuple[tuple[str, str] | None, str | None]:
    """Home: the card's target channel as (channel id, community id), with the reason there is none: "no_channel"
    or "unavailable". The verified channel the card links to, else PLAY_NOW_CHANNEL_ID, looked up over REST. A failed
    lookup is logged under `failed_event`, with ids and the exception type only.
    Subscription: (scope_target, sub.guild_id) with no REST call, since the channel was verified when it was set."""
    if scope.sub is not None:
        channel_id = scope_target(card, config, scope)
        if channel_id is None or scope.guild_id is None:
            return None, "no_channel"
        return (channel_id, scope.guild_id), None
    own = card.play_now_channel
    if own is not None and own.verified:
        return (own.channel_id, own.guild_id), None
    configured = config.play_now_channel_id
    if configured is None:
        return None, "no_channel"
    try:
        channel = await rest.get_channel(configured)
    except Exception as exc:  # noqa: BLE001 - an unreachable channel is refused, never raised
        log_event(log, failed_event, level=logging.WARNING, card_id=card.id, channel_id=configured,
                  reason=type(exc).__name__)
        return None, "unavailable"
    guild_id = channel.get("guild_id")
    if not is_snowflake(guild_id):
        return None, "unavailable"
    return (configured, guild_id), None
