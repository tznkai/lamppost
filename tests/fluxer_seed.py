# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helper: stores a card's, a copy's or the board's Fluxer message the way the poller does, through the bindings.

A copy is keyed by its subscription, so `copy` looks the subscription up by card and channel first. The subscription
must exist.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

from lamppost.domain import cards, subscriptions
from lamppost.domain.board import BoardState
from lamppost_fluxer import bindings


def card(conn: sqlite3.Connection, card_id: int, channel_id: str, message_id: str, rendered_hash: str | None) -> None:
    bindings.set_card_message(conn, card_id, channel_id, message_id, rendered_hash)


def copy(conn: sqlite3.Connection, card_id: int, channel_id: str, message_id: str, content_hash: str | None) -> None:
    sub = subscriptions.get(conn, card_id, channel_id)
    assert sub is not None, "subscribe the channel before storing its message"
    bindings.set_copy_message(conn, sub.id, message_id, content_hash)


def board(conn: sqlite3.Connection, channel_id: str, message_id: str, content_hash: str) -> None:
    bindings.set_board_message(conn, channel_id, message_id, content_hash)


# Views for assertions. The core rows keep the old message columns, which nothing reads any more. These return the
# same objects with the Fluxer message filled in from the bindings, so an assertion reads the message where it is posted.

def view_card(conn: sqlite3.Connection, card: cards.Card | None) -> cards.Card | None:
    if card is None:
        return None
    posted = bindings.card_message(conn, card.id)
    channel_id = None if posted is None else posted.channel_id
    message_id = None if posted is None else posted.message_id
    rendered_hash = None if posted is None else posted.rendered_hash
    return replace(card, channel_id=channel_id, message_id=message_id,
                   runtime=replace(card.runtime, rendered_hash=rendered_hash))


def view_copy(conn: sqlite3.Connection, sub: subscriptions.Subscription | None) -> subscriptions.Subscription | None:
    if sub is None:
        return None
    stored = bindings.copy_message(conn, sub.id)
    message_id = None if stored is None else stored.message_id
    content_hash = None if stored is None else stored.content_hash
    return replace(sub, message_id=message_id, content_hash=content_hash)


def view_board(conn: sqlite3.Connection) -> BoardState:
    stored = bindings.board_message(conn)
    if stored is None:
        return BoardState(None, None, None)
    return BoardState(stored.channel_id, stored.message_id, stored.content_hash)


def view_copies(conn: sqlite3.Connection, subs: list[subscriptions.Subscription]) -> list[subscriptions.Subscription]:
    return [view_copy(conn, sub) for sub in subs]
