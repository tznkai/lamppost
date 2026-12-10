# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The poll view a renderer reads. It is the adapter's: the linked session's message id and the count of sent ballot DMs
come from `bindings`."""

from __future__ import annotations

import sqlite3

from lamppost.domain import polls
from lamppost.domain.polls import PollView
from lamppost_fluxer import bindings


def view(conn: sqlite3.Connection, poll_id: int) -> PollView | None:
    poll = polls.get(conn, poll_id)
    if poll is None:
        return None
    title_row = conn.execute("SELECT title FROM cards WHERE id = ?", (poll.card_id,)).fetchone()
    if title_row is None:
        return None
    recipients, answered = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(answered), 0) FROM poll_ballots WHERE poll_id = ?", (poll_id,)).fetchone()
    reached = conn.execute("SELECT COUNT(*) FROM fluxer_ballot_message WHERE poll_id = ?", (poll_id,)).fetchone()[0]
    session_link = None
    if poll.session_id is not None:
        row = conn.execute("SELECT guild_id, channel_id FROM sessions WHERE id = ?", (poll.session_id,)).fetchone()
        message_id = None if row is None else bindings.session_message(conn, poll.session_id)
        session_link = None if row is None or message_id is None else (row[0], row[1], message_id)
    return PollView(poll=poll, card_title=title_row[0], options=tuple(polls.options(conn, poll_id)),
                    votes=tuple(polls.votes(conn, poll_id)), recipients=recipients, answered=answered, reached=reached,
                    session_link=session_link)
