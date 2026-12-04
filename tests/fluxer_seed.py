# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helper: stores a card's, a copy's or the board's Fluxer message the way the poller does, through the bindings,
and reads it back for assertions.

A copy is keyed by its subscription, so `copy` looks the subscription up by card and channel first. The subscription
must exist. The views are the core rows with the message filled in from the bindings: the core rows no longer carry
a Fluxer message, so an assertion that reads where a message is posted reads a view.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, fields
from typing import Any

from lamppost.domain import cards, polls, subscriptions
from lamppost.store.db import Database
from lamppost_fluxer import bindings


@dataclass(frozen=True)
class CardView(cards.Card):
    """A card, with where its message is posted and the hash of what it shows."""
    channel_id: str | None = None
    message_id: str | None = None
    rendered_hash: str | None = None


@dataclass(frozen=True)
class CopyView(subscriptions.Subscription):
    """A copy, with its message and the hash of what it shows."""
    message_id: str | None = None
    content_hash: str | None = None


@dataclass(frozen=True)
class BoardState:
    channel_id: str | None
    message_id: str | None
    content_hash: str | None


def card(conn: sqlite3.Connection, card_id: int, channel_id: str, message_id: str, rendered_hash: str | None) -> None:
    bindings.set_card_message(conn, card_id, channel_id, message_id, rendered_hash)


def copy(conn: sqlite3.Connection, card_id: int, channel_id: str, message_id: str, content_hash: str | None) -> None:
    sub = subscriptions.get(conn, card_id, channel_id)
    assert sub is not None, "subscribe the channel before storing its message"
    bindings.set_copy_message(conn, sub.id, message_id, content_hash)


def board(conn: sqlite3.Connection, channel_id: str, message_id: str, content_hash: str) -> None:
    bindings.set_board_message(conn, channel_id, message_id, content_hash)


def view_card(conn: sqlite3.Connection, card_row: cards.Card | None) -> CardView | None:
    if card_row is None:
        return None
    posted = bindings.card_message(conn, card_row.id)
    values = {f.name: getattr(card_row, f.name) for f in fields(cards.Card)}
    return CardView(**values,
                    channel_id=None if posted is None else posted.channel_id,
                    message_id=None if posted is None else posted.message_id,
                    rendered_hash=None if posted is None else posted.rendered_hash)


def view_copy(conn: sqlite3.Connection, sub: subscriptions.Subscription | None) -> CopyView | None:
    if sub is None:
        return None
    stored = bindings.copy_message(conn, sub.id)
    values = {f.name: getattr(sub, f.name) for f in fields(subscriptions.Subscription)}
    return CopyView(**values,
                    message_id=None if stored is None else stored.message_id,
                    content_hash=None if stored is None else stored.content_hash)


def view_copies(conn: sqlite3.Connection, subs: Sequence[subscriptions.Subscription]) -> list[CopyView | None]:
    return [view_copy(conn, sub) for sub in subs]


def view_board(conn: sqlite3.Connection) -> BoardState:
    stored = bindings.board_message(conn)
    if stored is None:
        return BoardState(None, None, None)
    return BoardState(stored.channel_id, stored.message_id, stored.content_hash)


def create_poll(conn: sqlite3.Connection, *, message_id: str, **poll: Any) -> int:
    """Stores a poll the way the adapter does: the row first, then its message bound to it. `poll` is the keyword arguments
    of `polls.create`. The scope must have no open poll, as `polls.create` requires."""
    poll_id = polls.create(conn, **poll)
    assert poll_id is not None, "the scope already has an open poll"
    bindings.set_poll_message(conn, poll_id, message_id)
    return poll_id


def ballot_dm(conn: sqlite3.Connection, poll_id: int, user_id: str, channel_id: str, message_id: str) -> None:
    """Binds a ballot's DM the way the adapter does after it sends the DM."""
    bindings.set_ballot_message(conn, poll_id, user_id, channel_id=channel_id, message_id=message_id)


async def shown_message(db: Database, poll_id: int) -> str:
    """The message a poll is shown in. The poll must be bound."""
    message_id = await db.run(lambda c: bindings.poll_message(c, poll_id))
    assert message_id is not None, "the poll is not shown"
    return message_id


async def dm_of(db: Database, poll_id: int, user_id: str) -> bindings.BallotMessage:
    """Where a ballot's DM was sent. The ballot must have been sent."""
    dm = (await db.run(lambda c: bindings.ballot_messages(c, poll_id))).get(user_id)
    assert dm is not None, "the ballot has no DM"
    return dm
