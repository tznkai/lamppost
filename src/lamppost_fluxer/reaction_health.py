# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reaction health: the channels where adding a reaction has failed, and the retry claims for them. This is reaction
state, so it is the adapter's. Synchronous SQL over one sqlite3 connection, run through `await db.run(fn)`.

Each write reports whether it changed a row, so the caller alerts the admins once per change.
"""

from __future__ import annotations

import sqlite3


def is_degraded(conn: sqlite3.Connection, channel_id: str) -> bool:
    return conn.execute("SELECT 1 FROM fluxer_reaction_degraded WHERE channel_id = ?", (channel_id,)).fetchone() is not None


def mark_degraded(conn: sqlite3.Connection, channel_id: str, now: int) -> bool:
    """Marks the channel degraded. True only when it was not already, so the admin DM fires once."""
    cur = conn.execute("INSERT INTO fluxer_reaction_degraded (channel_id, alerted_at, last_retry_at) VALUES (?, ?, ?) "
                       "ON CONFLICT (channel_id) DO NOTHING", (channel_id, now, now))
    return cur.rowcount == 1


def claim_retry(conn: sqlite3.Connection, channel_id: str, now: int, min_interval: int) -> bool:
    """Claims the next retry for a degraded channel, at most once per `min_interval` seconds. True when claimed."""
    cur = conn.execute("UPDATE fluxer_reaction_degraded SET last_retry_at = ? WHERE channel_id = ? AND last_retry_at <= ?",
                       (now, channel_id, now - min_interval))
    return cur.rowcount == 1


def release_retry(conn: sqlite3.Connection, channel_id: str, now: int, min_interval: int) -> bool:
    """Gives back a claimed retry whose answer said nothing about permission, so the next claim succeeds at once.
    True when the channel is degraded."""
    cur = conn.execute("UPDATE fluxer_reaction_degraded SET last_retry_at = ? WHERE channel_id = ?",
                       (now - min_interval, channel_id))
    return cur.rowcount == 1


def clear_degraded(conn: sqlite3.Connection, channel_id: str) -> bool:
    cur = conn.execute("DELETE FROM fluxer_reaction_degraded WHERE channel_id = ?", (channel_id,))
    return cur.rowcount == 1
