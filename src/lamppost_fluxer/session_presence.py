# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer message an RSVP reaction was made on, or last seen on: the origin of a presence row whose mirror it came
through. The core keeps the mirror (`rsvp_presence.via_sub_id`); this module keeps the message in `fluxer_rsvp_origin`.
Every write runs in the transaction that writes the presence row, so the two never disagree.

A row is predated when its origin's current mirror is not the message the row was seen on: that mirror was posted after
the reaction, so it cannot show the reaction. The startup reconcile carries such a row instead of reading it as removed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from lamppost.domain import sessions


class PresenceOrigins:
    """The adapter's side of the core's `RsvpOrigins` port."""

    def after_presence(self, conn: sqlite3.Connection, session_id: int, user_id: str, choice: str,
                       via_sub_id: int | None) -> None:
        """After the core stored a reaction through `via_sub_id`. The origin moves only when the stored row came through
        that same mirror (or home, for a home reaction). A mirror reaction on a row from another mirror changes nothing."""
        row = conn.execute("SELECT via_sub_id FROM rsvp_presence WHERE session_id = ? AND user_id = ? AND choice = ? "
                           "AND implicit = 0", (session_id, user_id, choice)).fetchone()
        if row is not None and row[0] == via_sub_id:
            _record(conn, session_id, user_id, choice, via_sub_id)

    def after_hold(self, conn: sqlite3.Connection, session_id: int, user_id: str) -> None:
        """After the core moved every real row of a user to the origin it was given."""
        for choice, via_sub_id in conn.execute(
                "SELECT choice, via_sub_id FROM rsvp_presence WHERE session_id = ? AND user_id = ? AND implicit = 0",
                (session_id, user_id)).fetchall():
            _record(conn, session_id, user_id, choice, via_sub_id)


def after_reconcile(conn: sqlite3.Connection, session_id: int, via: Mapping[str, int | None],
                    kept: frozenset[tuple[str, str]]) -> None:
    """After the core's reconcile with a known origin for each user: every real row not in `kept` takes its user's
    origin, the message of that mirror now. The rows in `kept` keep their origin as it is."""
    for user_id, choice in conn.execute(
            "SELECT user_id, choice FROM rsvp_presence WHERE session_id = ? AND implicit = 0",
            (session_id,)).fetchall():
        if (user_id, choice) not in kept:
            _record(conn, session_id, user_id, choice, via.get(user_id))


def predated_rows(conn: sqlite3.Connection, session_id: int) -> list[tuple[str, str, int]]:
    """The real RSVP rows of a session whose origin's current mirror is not the message the row was seen on (or that
    have no origin message at all). Each is (user id, choice, subscription id), in arrival order."""
    rows = conn.execute(
        "SELECT r.user_id, r.choice, r.via_sub_id FROM rsvp_presence r "
        "JOIN fluxer_mirror_message m ON m.session_id = r.session_id AND m.sub_id = r.via_sub_id "
        "LEFT JOIN fluxer_rsvp_origin o ON o.session_id = r.session_id AND o.user_id = r.user_id AND o.choice = r.choice "
        "WHERE r.session_id = ? AND r.implicit = 0 AND o.via_message_id IS NOT m.message_id",
        (session_id,)).fetchall()
    return sorted(((user_id, choice, sub_id) for user_id, choice, sub_id in rows),
                  key=lambda row: sessions.arrival_key(row[0]))


def _record(conn: sqlite3.Connection, session_id: int, user_id: str, choice: str, via_sub_id: int | None) -> None:
    """Sets one row's origin message: the current message of its mirror, or none for home (or a mirror that is gone)."""
    conn.execute("DELETE FROM fluxer_rsvp_origin WHERE session_id = ? AND user_id = ? AND choice = ?",
                 (session_id, user_id, choice))
    if via_sub_id is None:
        return
    conn.execute(
        "INSERT INTO fluxer_rsvp_origin (session_id, user_id, choice, via_message_id) "
        "SELECT ?, ?, ?, message_id FROM fluxer_mirror_message WHERE session_id = ? AND sub_id = ?",
        (session_id, user_id, choice, session_id, via_sub_id))
