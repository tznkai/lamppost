# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the Fluxer bot's card, copy and board messages live. The only module that reads or writes the `fluxer_*`
tables, so the core never sees a Fluxer id.

Each compare-and-set names the message it expects and changes nothing when that message is no longer stored. A
MESSAGE_DELETE can race the poller, so the clear and the hash write must not store over a newer message. Each
returns the truthiness, or the card id, that the store function it replaces returned.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from lamppost.domain import cards, sessions, subscriptions
from lamppost.ports import SurfaceRef


@dataclass(frozen=True)
class CardMessage:
    channel_id: str
    message_id: str
    rendered_hash: str | None


@dataclass(frozen=True)
class CopyMessage:
    message_id: str
    content_hash: str | None


@dataclass(frozen=True)
class BoardMessage:
    channel_id: str
    message_id: str
    content_hash: str | None


# Card messages ------------------------------------------------------------------------------------------------

def card_message(conn: sqlite3.Connection, card_id: int) -> CardMessage | None:
    row = conn.execute("SELECT channel_id, message_id, rendered_hash FROM fluxer_card_message WHERE card_id = ?",
                       (card_id,)).fetchone()
    return None if row is None else CardMessage(row[0], row[1], row[2])


def set_card_message(conn: sqlite3.Connection, card_id: int, channel_id: str, message_id: str,
                     rendered_hash: str | None) -> None:
    """Stores a newly posted card message. It replaces whatever message the card held."""
    conn.execute(
        "INSERT INTO fluxer_card_message (card_id, channel_id, message_id, rendered_hash) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (card_id) DO UPDATE SET channel_id = excluded.channel_id, message_id = excluded.message_id, "
        "rendered_hash = excluded.rendered_hash",
        (card_id, channel_id, message_id, rendered_hash))


def set_card_hash_if(conn: sqlite3.Connection, card_id: int, channel_id: str, message_id: str,
                     rendered_hash: str) -> bool:
    """Stores the rendered hash only while the card still holds this message. Returns whether a row changed."""
    cur = conn.execute("UPDATE fluxer_card_message SET rendered_hash = ? "
                       "WHERE card_id = ? AND channel_id = ? AND message_id = ?",
                       (rendered_hash, card_id, channel_id, message_id))
    return cur.rowcount == 1


def clear_card_message_if(conn: sqlite3.Connection, channel_id: str, message_id: str) -> int | None:
    """Forgets the card message only if it is still this one. Returns the card id, or None when it moved on."""
    rows = conn.execute("DELETE FROM fluxer_card_message WHERE channel_id = ? AND message_id = ? RETURNING card_id",
                        (channel_id, message_id)).fetchall()
    return rows[0][0] if rows else None


def forget_card_message(conn: sqlite3.Connection, card_id: int) -> None:
    """Forgets the card's message whatever it is, for an archive."""
    conn.execute("DELETE FROM fluxer_card_message WHERE card_id = ?", (card_id,))


# Copy messages ------------------------------------------------------------------------------------------------

def copy_message(conn: sqlite3.Connection, sub_id: int) -> CopyMessage | None:
    row = conn.execute("SELECT message_id, content_hash FROM fluxer_copy_message WHERE sub_id = ?",
                       (sub_id,)).fetchone()
    return None if row is None else CopyMessage(row[0], row[1])


def set_copy_message(conn: sqlite3.Connection, sub_id: int, message_id: str, content_hash: str | None) -> None:
    """Stores a copy's message. It replaces whatever message the copy held."""
    conn.execute(
        "INSERT INTO fluxer_copy_message (sub_id, message_id, content_hash) VALUES (?, ?, ?) "
        "ON CONFLICT (sub_id) DO UPDATE SET message_id = excluded.message_id, content_hash = excluded.content_hash",
        (sub_id, message_id, content_hash))


def set_copy_hash_if(conn: sqlite3.Connection, sub_id: int, message_id: str, content_hash: str) -> bool:
    """Stores the hash only while the copy still holds this message. Returns whether a row changed."""
    cur = conn.execute("UPDATE fluxer_copy_message SET content_hash = ? WHERE sub_id = ? AND message_id = ?",
                       (content_hash, sub_id, message_id))
    return cur.rowcount == 1


def clear_copy_message_if(conn: sqlite3.Connection, channel_id: str, message_id: str) -> int | None:
    """Forgets a copy's message only if it is still this one, in this channel. Returns the card id, or None."""
    rows = conn.execute(
        "DELETE FROM fluxer_copy_message WHERE message_id = ? "
        "AND sub_id IN (SELECT id FROM card_subscription WHERE channel_id = ?) RETURNING sub_id",
        (message_id, channel_id)).fetchall()
    if not rows:
        return None
    return conn.execute("SELECT card_id FROM card_subscription WHERE id = ?", (rows[0][0],)).fetchone()[0]


def clear_copy_messages(conn: sqlite3.Connection, card_id: int) -> None:
    """Forgets the messages of every copy of the card. The subscriptions stay, so publishing again posts them afresh."""
    conn.execute("DELETE FROM fluxer_copy_message WHERE sub_id IN "
                 "(SELECT id FROM card_subscription WHERE card_id = ?)", (card_id,))


# The board ----------------------------------------------------------------------------------------------------

def board_message(conn: sqlite3.Connection) -> BoardMessage | None:
    row = conn.execute("SELECT channel_id, message_id, content_hash FROM fluxer_board_message WHERE id = 1").fetchone()
    return None if row is None else BoardMessage(row[0], row[1], row[2])


def set_board_message(conn: sqlite3.Connection, channel_id: str, message_id: str, content_hash: str) -> None:
    """Stores a newly posted board. It replaces whatever was stored before, including another channel's message."""
    conn.execute(
        "INSERT INTO fluxer_board_message (id, channel_id, message_id, content_hash) VALUES (1, ?, ?, ?) "
        "ON CONFLICT (id) DO UPDATE SET channel_id = excluded.channel_id, message_id = excluded.message_id, "
        "content_hash = excluded.content_hash",
        (channel_id, message_id, content_hash))


def set_board_hash_if(conn: sqlite3.Connection, channel_id: str, message_id: str, content_hash: str) -> bool:
    """Stores the content hash only while the board still holds this message. Returns whether a row changed."""
    cur = conn.execute("UPDATE fluxer_board_message SET content_hash = ? WHERE id = 1 AND channel_id = ? "
                       "AND message_id = ?", (content_hash, channel_id, message_id))
    return cur.rowcount == 1


def clear_board_message_if(conn: sqlite3.Connection, channel_id: str, message_id: str) -> bool:
    """Forgets the board message only if it is still the stored one. Returns whether it was forgotten."""
    cur = conn.execute("DELETE FROM fluxer_board_message WHERE id = 1 AND channel_id = ? AND message_id = ?",
                       (channel_id, message_id))
    return cur.rowcount == 1


# Session messages ---------------------------------------------------------------------------------------------

def session_message(conn: sqlite3.Connection, session_id: int) -> str | None:
    """The home message of a session, or None while it has none: between the store and the show, or after a failed show
    before its row is removed."""
    row = conn.execute("SELECT message_id FROM fluxer_session_message WHERE session_id = ?", (session_id,)).fetchone()
    return None if row is None else row[0]


def set_session_message(conn: sqlite3.Connection, session_id: int, message_id: str) -> None:
    """Binds a stored session to the message it was shown in. A session has one home message, set once."""
    conn.execute("INSERT INTO fluxer_session_message (session_id, message_id) VALUES (?, ?)", (session_id, message_id))


def clear_session_message_if(conn: sqlite3.Connection, session_id: int, message_id: str) -> bool:
    """Forgets a session's message only if it is still this one. Returns whether it was forgotten. Kept for the Phase 5
    session retire; no production caller yet."""
    cur = conn.execute("DELETE FROM fluxer_session_message WHERE session_id = ? AND message_id = ?",
                       (session_id, message_id))
    return cur.rowcount == 1


def clear_unbound_upcoming(conn: sqlite3.Connection) -> sessions.Unshown:
    """Removes every upcoming session that has no home message: one stored and never shown, left by a crash between the
    store and the bind, or by a failed undo. Only startup calls it, before the gateway and the poller start, so no show is
    in flight. The candidates are read and the core deletes them in this one transaction, and the core deletes each only
    while it is still upcoming. Returns the core's result: the removed session ids and the ids whose series ended."""
    rows = conn.execute(
        "SELECT s.id FROM sessions s WHERE s.state = 'upcoming' "
        "AND NOT EXISTS (SELECT 1 FROM fluxer_session_message m WHERE m.session_id = s.id) ORDER BY s.id").fetchall()
    return sessions.delete_unshown(conn, [row[0] for row in rows])


def session_for_message(conn: sqlite3.Connection, message_id: str) -> int | None:
    """The session whose home message this is, or None. A mirror is not a home message: see the mirrors module."""
    row = conn.execute("SELECT session_id FROM fluxer_session_message WHERE message_id = ?", (message_id,)).fetchone()
    return None if row is None else row[0]


# Lookup -------------------------------------------------------------------------------------------------------

def surface_for_message(conn: sqlite3.Connection, message_id: str) -> SurfaceRef | None:
    """What a Fluxer message is, from its id: the board (object id 1), a card (its card id), a copy (its
    subscription id) or a session (its session id). None for any other message. The caller checks the channel and
    the card's state."""
    if conn.execute("SELECT 1 FROM fluxer_board_message WHERE message_id = ?", (message_id,)).fetchone():
        return SurfaceRef("board", 1)
    row = conn.execute("SELECT card_id FROM fluxer_card_message WHERE message_id = ?", (message_id,)).fetchone()
    if row is not None:
        return SurfaceRef("server", row[0])
    row = conn.execute("SELECT sub_id FROM fluxer_copy_message WHERE message_id = ?", (message_id,)).fetchone()
    if row is not None:
        return SurfaceRef("copy", row[0])
    row = conn.execute("SELECT session_id FROM fluxer_session_message WHERE message_id = ?", (message_id,)).fetchone()
    if row is not None:
        return SurfaceRef("session", row[0])
    return None


def card_for_message(conn: sqlite3.Connection, message_id: str) -> cards.Card | None:
    """The card whose own message this is, for a lookup from a reaction or a message event. Core 0012 dropped the
    card's message columns, so use `card_message` for where the card is posted."""
    row = conn.execute("SELECT card_id FROM fluxer_card_message WHERE message_id = ?", (message_id,)).fetchone()
    return None if row is None else cards.get_by_id(conn, row[0])


def subscription_for_message(conn: sqlite3.Connection, message_id: str) -> subscriptions.Subscription | None:
    """The copy whose message this is. Core 0012 dropped the copy's message columns, so use `copy_message` for where the
    copy is posted."""
    row = conn.execute("SELECT sub_id FROM fluxer_copy_message WHERE message_id = ?", (message_id,)).fetchone()
    return None if row is None else subscriptions.get_by_id(conn, row[0])
