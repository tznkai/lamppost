# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One raw player sample per server evaluation. `classify` is pure; `write_sample` runs one INSERT on the connection it is
given and writes only while the card is still live."""

from __future__ import annotations

import sqlite3

from lamppost.domain.cards import Card
from lamppost.ports import PowerState, ProbeFailed, ProbeResult
from lamppost.stats.timeline import Sample

_STOPPED = frozenset({PowerState.OFFLINE, PowerState.SUSPENDED})


def classify(card: Card, power: PowerState | None, probe: ProbeResult | ProbeFailed | None, *, raised: bool,
             ts: int) -> Sample | None:
    """The sample for one evaluation. None when the card has no probe (no player stats at all). A raised evaluation is
    failed. A manager OFFLINE or SUSPENDED is off, with 0 online and no max. Any other manager state that is not RUNNING
    is failed. A probe result (with no manager, or with a RUNNING one) is up, with its counts. Anything else is failed.
    `power` is None when the card has no manager; `probe` is None when no probe ran."""
    if card.probe is None:
        return None
    if raised:
        return Sample(ts, "failed", None, None)
    if power in _STOPPED:
        return Sample(ts, "off", 0, None)
    if power is not None and power is not PowerState.RUNNING:
        return Sample(ts, "failed", None, None)
    if isinstance(probe, ProbeResult):
        return Sample(ts, "up", probe.counts.online, probe.counts.max)
    return Sample(ts, "failed", None, None)


def forget_server(conn: sqlite3.Connection, server_id: int) -> None:
    """Deletes one server's samples and buckets, in the caller's transaction. The grid is kept: it is the long-term record
    that adoption can move to a new server."""
    conn.execute("DELETE FROM stat_sample WHERE server_id = ?", (server_id,))
    conn.execute("DELETE FROM stat_bucket WHERE server_id = ?", (server_id,))


def write_sample(conn: sqlite3.Connection, server_id: int, sample: Sample) -> None:
    """Inserts one sample. The guard makes a write for a card that is no longer live a no-op."""
    conn.execute(
        "INSERT INTO stat_sample (server_id, ts, state, online, max) "
        "SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM cards WHERE id = ? AND state = 'live')",
        (server_id, sample.ts, sample.state, sample.online, sample.max, server_id))
