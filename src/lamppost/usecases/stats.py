# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stats use cases. `adopt_stats` moves an archived server's grid into a re-added one, once.

It runs on the caller's connection and does not open a transaction of its own: the caller's one transaction (`db.run`)
makes the checks and the merge atomic, so a refusal changes nothing."""

from __future__ import annotations

import logging
import sqlite3

from lamppost.domain.policy import Admins
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Done, Outcome, Refused

log = logging.getLogger(__name__)


def adopt_stats(conn: sqlite3.Connection, *, admins: Admins, actor: ActorRef, new_server_id: int,
                archived_server_id: int, now: int) -> Outcome:
    """Merges the archived server's grid sums and counts into the new server's grid, deletes the archived grid and
    records the adoption. Refused, with nothing changed, unless: the actor is an admin, the two ids differ, the source is
    archived, the target exists and is not archived, and the source has not been adopted before."""
    if not admins.is_admin(actor):
        return Refused("not_admin")
    if new_server_id == archived_server_id:
        return Refused("same_server")
    source = conn.execute("SELECT state FROM cards WHERE id = ?", (archived_server_id,)).fetchone()
    if source is None or source[0] != "archived":
        return Refused("source_not_archived")
    target = conn.execute("SELECT state FROM cards WHERE id = ?", (new_server_id,)).fetchone()
    if target is None or target[0] == "archived":
        return Refused("target_not_found")
    if conn.execute("SELECT 1 FROM stat_adoption WHERE source_server_id = ?", (archived_server_id,)).fetchone():
        return Refused("already_adopted")
    conn.execute(
        "INSERT INTO stat_grid (server_id, weekday, slot, sum, n) "
        "SELECT ?, weekday, slot, sum, n FROM stat_grid WHERE server_id = ? "
        "ON CONFLICT (server_id, weekday, slot) DO UPDATE SET "
        "sum = stat_grid.sum + excluded.sum, n = stat_grid.n + excluded.n",
        (new_server_id, archived_server_id))
    conn.execute("DELETE FROM stat_grid WHERE server_id = ?", (archived_server_id,))
    conn.execute(
        "INSERT INTO stat_adoption (source_server_id, target_server_id, adopted_at) VALUES (?, ?, ?)",
        (archived_server_id, new_server_id, now))
    log_event(log, "stats_adopted", card_id=new_server_id)
    return Done(new_server_id)
