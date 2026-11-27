# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helpers for sessions that are shown: the store and the home message binding that the adapter writes after it."""

from __future__ import annotations

import sqlite3

from lamppost.domain import sessions
from lamppost.domain.sessions import Session
from lamppost_fluxer import bindings


def shown_session(conn: sqlite3.Connection, *, message_id: str, **fields: object) -> int:
    """Stores a session with `sessions.add` and binds it to `message_id`, as a shown session is in the adapter."""
    session_id = sessions.add(conn, **fields)   # type: ignore[arg-type]
    bindings.set_session_message(conn, session_id, message_id)
    return session_id


def session_by_message(conn: sqlite3.Connection, message_id: str) -> Session | None:
    """The session whose home message this is, or None."""
    session_id = bindings.session_for_message(conn, message_id)
    return None if session_id is None else sessions.get(conn, session_id)


def home_message(conn: sqlite3.Connection, session_id: int) -> str | None:
    """The session's home message id, or None while it has none."""
    return bindings.session_message(conn, session_id)
