# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interaction settings: the global switch and the per-card off switch. Synchronous SQL over one sqlite3 connection,
run through `await db.run(fn)` like the card store.

Each write reports whether it changed a row, so the caller alerts the admins once per change.
"""

from __future__ import annotations

import sqlite3


def enabled(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT enabled FROM interactions WHERE id = 1").fetchone()[0])


def set_enabled(conn: sqlite3.Connection, on: bool) -> bool:
    cur = conn.execute("UPDATE interactions SET enabled = ? WHERE id = 1 AND enabled <> ?", (int(on), int(on)))
    return cur.rowcount == 1


def card_off(conn: sqlite3.Connection, card_id: int) -> bool:
    return conn.execute("SELECT 1 FROM card_interactions_off WHERE card_id = ?", (card_id,)).fetchone() is not None


def set_card_off(conn: sqlite3.Connection, card_id: int, off: bool) -> bool:
    if off:
        cur = conn.execute("INSERT INTO card_interactions_off (card_id) VALUES (?) "
                           "ON CONFLICT (card_id) DO NOTHING", (card_id,))
    else:
        cur = conn.execute("DELETE FROM card_interactions_off WHERE card_id = ?", (card_id,))
    return cur.rowcount == 1
