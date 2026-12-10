# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helpers that store a row the way the adapter does, with its Fluxer binding in the same transaction."""

from __future__ import annotations

import sqlite3

from lamppost.domain import play_now
from lamppost_fluxer import bindings


def add_play_now(conn: sqlite3.Connection, *, message_id: str, **fields: object) -> int:
    """Stores one live play-now post and binds its message, as the adapter does. Returns the post's id."""
    row_id = play_now.add(conn, **fields)  # type: ignore[arg-type]
    bindings.set_play_now_message(conn, row_id, message_id)
    return row_id
