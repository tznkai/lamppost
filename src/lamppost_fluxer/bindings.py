# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the Fluxer bot's card, copy and board messages live. The only module that reads or writes the `fluxer_*`
tables, so the core never sees a Fluxer id.

Each compare-and-set names the message it expects and changes nothing when that message is no longer stored. A
MESSAGE_DELETE can race the poller, so the clear and the hash write must not store over a newer message. Each
returns the truthiness, or the card id, that the store function it replaces returned.

The adapter's other stores of `fluxer_*` tables are the modules that name them: `mirrors.py` (the mirrors),
`session_presence.py` (the RSVP origins) and `reaction_health.py` (the degraded channels). The core never sees one.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from collections.abc import Iterable

from lamppost.domain import cards, play_now, polls, sessions, subscriptions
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


# Poll messages and ballot DMs ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class BallotMessage:
    channel_id: str
    message_id: str


def poll_message(conn: sqlite3.Connection, poll_id: int) -> str | None:
    """The message a poll is shown in, or None while it has none: a stored poll is not shown until it is bound, and a
    poll whose post failed is deleted instead. Every reader of a poll's message goes through here."""
    row = conn.execute("SELECT message_id FROM fluxer_poll_message WHERE poll_id = ?", (poll_id,)).fetchone()
    return None if row is None else row[0]


def is_bound_poll(conn: sqlite3.Connection, poll_id: int) -> bool:
    """Whether a poll is shown. A poll that is stored but not yet bound is not reachable by ballots, reminders, the close
    job, `!poll` or a vote: each of those checks this first."""
    return conn.execute("SELECT 1 FROM fluxer_poll_message WHERE poll_id = ?", (poll_id,)).fetchone() is not None


def set_poll_message(conn: sqlite3.Connection, poll_id: int, message_id: str) -> None:
    """Binds a stored poll to the message it was shown in. A poll has one message, set once. A message id already bound
    to another poll raises IntegrityError, which the caller treats as a failed bind."""
    conn.execute("INSERT INTO fluxer_poll_message (poll_id, message_id) VALUES (?, ?)", (poll_id, message_id))


def clear_poll_message_if(conn: sqlite3.Connection, poll_id: int, message_id: str) -> bool:
    """Forgets a poll's message only if it is still this one. Returns whether it was forgotten. No production caller yet:
    a failed show removes the whole poll instead."""
    cur = conn.execute("DELETE FROM fluxer_poll_message WHERE poll_id = ? AND message_id = ?", (poll_id, message_id))
    return cur.rowcount == 1


def poll_for_message(conn: sqlite3.Connection, message_id: str) -> int | None:
    """The poll shown in this message, or None."""
    row = conn.execute("SELECT poll_id FROM fluxer_poll_message WHERE message_id = ?", (message_id,)).fetchone()
    return None if row is None else row[0]


def clear_unbound_open_polls(conn: sqlite3.Connection) -> list[int]:
    """Removes every open poll that has no message: one stored and never shown, left by a crash between the store and the
    bind. Only startup calls it, before the gateway and the poller start, so no post is in flight. The candidates are
    read here and the core deletes each one only while it is still open. Returns the removed poll ids, in id order. A
    runoff child removed this way leaves its parent as it is (see `polls.delete_open`)."""
    rows = conn.execute(
        "SELECT p.id FROM polls p WHERE p.state = 'open' "
        "AND NOT EXISTS (SELECT 1 FROM fluxer_poll_message m WHERE m.poll_id = p.id) ORDER BY p.id").fetchall()
    return [poll_id for (poll_id,) in rows if polls.delete_open(conn, poll_id)]


def ballot_message(conn: sqlite3.Connection, poll_id: int, user_id: str) -> BallotMessage | None:
    """Where a ballot's DM is, or None while no DM was sent (a failed DM, or a ballot not yet sent)."""
    row = conn.execute("SELECT dm_channel_id, dm_message_id FROM fluxer_ballot_message WHERE poll_id = ? AND user_id = ?",
                       (poll_id, user_id)).fetchone()
    return None if row is None else BallotMessage(row[0], row[1])


def ballot_messages(conn: sqlite3.Connection, poll_id: int) -> dict[str, BallotMessage]:
    """Every sent ballot DM of a poll, keyed by user id."""
    rows = conn.execute("SELECT user_id, dm_channel_id, dm_message_id FROM fluxer_ballot_message WHERE poll_id = ?",
                        (poll_id,)).fetchall()
    return {user_id: BallotMessage(channel_id, message_id) for user_id, channel_id, message_id in rows}


def set_ballot_message(conn: sqlite3.Connection, poll_id: int, user_id: str, *, channel_id: str,
                       message_id: str) -> None:
    """Stores a ballot's DM after it is sent. It replaces the DM the ballot held. The ballot must exist (foreign key)."""
    conn.execute(
        "INSERT INTO fluxer_ballot_message (poll_id, user_id, dm_channel_id, dm_message_id) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (poll_id, user_id) DO UPDATE SET dm_channel_id = excluded.dm_channel_id, "
        "dm_message_id = excluded.dm_message_id", (poll_id, user_id, channel_id, message_id))


# Play-now messages ---------------------------------------------------------------------------------------------

def play_now_message(conn: sqlite3.Connection, play_now_id: int) -> str | None:
    row = conn.execute("SELECT message_id FROM fluxer_play_now_message WHERE play_now_id = ?",
                       (play_now_id,)).fetchone()
    return None if row is None else row[0]


def play_now_messages(conn: sqlite3.Connection, play_now_ids: Iterable[int]) -> dict[int, str]:
    """The message of each given play-now post that has one, keyed by the post's id."""
    ids = sorted(set(play_now_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT play_now_id, message_id FROM fluxer_play_now_message WHERE play_now_id IN ({marks})",
                        ids).fetchall()
    return {play_now_id: message_id for play_now_id, message_id in rows}


def set_play_now_message(conn: sqlite3.Connection, play_now_id: int, message_id: str) -> None:
    """Binds a stored play-now post to the message it was posted as. The adapter stores the post and binds it in one
    transaction, so a post is never stored without its binding."""
    conn.execute("INSERT INTO fluxer_play_now_message (play_now_id, message_id) VALUES (?, ?)",
                 (play_now_id, message_id))


def live_play_now_for_message(conn: sqlite3.Connection, message_id: str) -> play_now.PlayNow | None:
    """The live play-now post this message is, or None."""
    row = conn.execute("SELECT play_now_id FROM fluxer_play_now_message WHERE message_id = ?", (message_id,)).fetchone()
    if row is None:
        return None
    post = play_now.get_by_id(conn, row[0])
    return post if post is not None and post.state == "live" else None


# Wake request DMs -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class AdminDm:
    card_id: int
    admin_id: str
    kind: str         # 'request' | 'signal'
    channel_id: str
    message_id: str
    opened_at: int


def wake_dms(conn: sqlite3.Connection, card_id: int) -> list[AdminDm]:
    rows = conn.execute("SELECT card_id, admin_id, kind, channel_id, message_id, opened_at FROM fluxer_wake_dm "
                        "WHERE card_id = ? ORDER BY admin_id", (card_id,)).fetchall()
    return [AdminDm(*row) for row in rows]


def put_wake_dm(conn: sqlite3.Connection, dm: AdminDm) -> None:
    conn.execute(
        "INSERT INTO fluxer_wake_dm (card_id, admin_id, kind, channel_id, message_id, opened_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (card_id, admin_id) DO UPDATE SET kind = excluded.kind, channel_id = excluded.channel_id, "
        "message_id = excluded.message_id, opened_at = excluded.opened_at",
        (dm.card_id, dm.admin_id, dm.kind, dm.channel_id, dm.message_id, dm.opened_at))


def drop_wake_dms(conn: sqlite3.Connection, card_id: int) -> None:
    conn.execute("DELETE FROM fluxer_wake_dm WHERE card_id = ?", (card_id,))


# Lookup -------------------------------------------------------------------------------------------------------

def surface_for_message(conn: sqlite3.Connection, message_id: str) -> SurfaceRef | None:
    """What a Fluxer message is, from its id: the board (object id 1), a card (its card id), a copy (its
    subscription id), a session (its session id) or a poll (its poll id). None for any other message. The caller checks the channel and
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
    row = conn.execute("SELECT poll_id FROM fluxer_poll_message WHERE message_id = ?", (message_id,)).fetchone()
    if row is not None:
        return SurfaceRef("poll", row[0])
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


# The weekly heatmap --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FallbackMessage:
    channel_id: str
    message_id: str


def heatmap(conn: sqlite3.Connection, card_id: int) -> bytes | None:
    """The latest weekly PNG of the card, or None before the first weekly run that drew one."""
    row = conn.execute("SELECT png FROM fluxer_heatmap WHERE card_id = ?", (card_id,)).fetchone()
    return None if row is None else bytes(row[0])


def set_heatmap(conn: sqlite3.Connection, card_id: int, week_start: str, png: bytes) -> None:
    """Keeps only the latest image of the card: a later week replaces the earlier one."""
    conn.execute(
        "INSERT INTO fluxer_heatmap (card_id, week_start, png) VALUES (?, ?, ?) "
        "ON CONFLICT (card_id) DO UPDATE SET week_start = excluded.week_start, png = excluded.png",
        (card_id, week_start, png))


def fallback(conn: sqlite3.Connection, card_id: int, sub_id: int) -> FallbackMessage | None:
    """The fallback image message of one surface: sub_id 0 for the card's home message, else a copy's subscription id."""
    row = conn.execute("SELECT channel_id, message_id FROM fluxer_heatmap_fallback WHERE card_id = ? AND sub_id = ?",
                       (card_id, sub_id)).fetchone()
    return None if row is None else FallbackMessage(row[0], row[1])


def fallbacks_for_sub(conn: sqlite3.Connection, sub_id: int) -> list[FallbackMessage]:
    """The fallback image messages of one copy (at most one: a copy belongs to one card)."""
    rows = conn.execute("SELECT channel_id, message_id FROM fluxer_heatmap_fallback WHERE sub_id = ?",
                        (sub_id,)).fetchall()
    return [FallbackMessage(row[0], row[1]) for row in rows]


def set_fallback(conn: sqlite3.Connection, card_id: int, sub_id: int, channel_id: str, message_id: str) -> None:
    """Stores a surface's fallback message, which replaces the one it held."""
    conn.execute(
        "INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (card_id, sub_id) DO UPDATE SET channel_id = excluded.channel_id, "
        "message_id = excluded.message_id",
        (card_id, sub_id, channel_id, message_id))


def clear_fallback_if(conn: sqlite3.Connection, card_id: int, sub_id: int, message_id: str) -> bool:
    """Forgets a surface's fallback only while it is still this message. Returns whether a row was removed."""
    cur = conn.execute("DELETE FROM fluxer_heatmap_fallback WHERE card_id = ? AND sub_id = ? AND message_id = ?",
                       (card_id, sub_id, message_id))
    return cur.rowcount == 1


def clear_fallbacks_for_sub(conn: sqlite3.Connection, sub_id: int) -> None:
    """Forgets every fallback row of one copy, for an unsubscribe or an archive."""
    conn.execute("DELETE FROM fluxer_heatmap_fallback WHERE sub_id = ?", (sub_id,))


def fallbacks_for_card(conn: sqlite3.Connection, card_id: int) -> list[FallbackMessage]:
    """Every fallback image message of one card: its home message's, and each copy's."""
    rows = conn.execute("SELECT channel_id, message_id FROM fluxer_heatmap_fallback WHERE card_id = ?",
                        (card_id,)).fetchall()
    return [FallbackMessage(row[0], row[1]) for row in rows]


def clear_fallbacks_for_card(conn: sqlite3.Connection, card_id: int) -> None:
    """Forgets every fallback row of one card, for an archive."""
    conn.execute("DELETE FROM fluxer_heatmap_fallback WHERE card_id = ?", (card_id,))
