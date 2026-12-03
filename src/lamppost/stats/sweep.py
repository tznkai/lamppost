# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sweep: closes each finished 15-minute bucket after the watermark, stores it once, and folds it into the grid.

`sweep` runs on one connection that the caller opened inside its own transaction. It reads no clock; the caller passes
`now`. Idempotence comes from the bucket primary key: `INSERT OR IGNORE` makes a bucket that already exists a no-op, so
its fold happens once, even when the watermark is moved back."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, tzinfo

from lamppost.stats import timeline
from lamppost.stats.timeline import BUCKET_SECONDS, FOLD_MIN_OBSERVED, Sample

SWEEP_GRACE_SECONDS = 60   # a bucket [s, s + 900) closes at s + 900 + 60


@dataclass(frozen=True)
class SweepResult:
    buckets: int   # buckets newly stored by this run
    folded: int    # of those, the ones that reached FOLD_MIN_OBSERVED and were added to the grid


def watermark(conn: sqlite3.Connection) -> int | None:
    """The sweep watermark: the start of the first bucket not yet swept, or None before the first sweep."""
    return conn.execute("SELECT watermark_ts FROM stat_sweep WHERE id = 1").fetchone()[0]


def _set_watermark(conn: sqlite3.Connection, value: int) -> None:
    conn.execute("UPDATE stat_sweep SET watermark_ts = ? WHERE id = 1", (value,))


def sweep(conn: sqlite3.Connection, *, now: int, carry: int, tz: tzinfo) -> SweepResult:
    """Closes every bucket whose grace has passed, as far back as the watermark, then moves the watermark past it.

    With no watermark, the sweep starts at the bucket of the oldest sample. With no samples at all, it sets the watermark
    to the current bucket and returns."""
    current = watermark(conn)
    if current is None:
        oldest = conn.execute("SELECT min(ts) FROM stat_sample").fetchone()[0]
        if oldest is None:
            _set_watermark(conn, _floor(now))
            return SweepResult(0, 0)
        current = _floor(oldest)
        _set_watermark(conn, current)
    buckets = folded = 0
    start = current
    while start + BUCKET_SECONDS + SWEEP_GRACE_SECONDS <= now:
        for server_id, samples in _samples_near(conn, start, carry).items():
            stats = timeline.bucket(samples, start, carry)
            if stats is None:
                continue
            inserted = conn.execute(
                "INSERT OR IGNORE INTO stat_bucket (server_id, start_ts, min, max, mean, median, observed_s, capacity) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (server_id, start, stats.min, stats.max, stats.mean, stats.median, stats.observed_s,
                 stats.capacity)).rowcount
            if inserted == 1:
                buckets += 1
                if stats.observed_s >= FOLD_MIN_OBSERVED:
                    _fold(conn, server_id, start, stats.mean, tz)
                    folded += 1
        start += BUCKET_SECONDS
        _set_watermark(conn, start)
    return SweepResult(buckets, folded)


def _samples_near(conn: sqlite3.Connection, start: int, carry: int) -> dict[int, list[Sample]]:
    """Each server's samples that can affect the bucket at `start`: those from `carry` seconds before it, to its end."""
    rows = conn.execute(
        "SELECT server_id, ts, state, online, max FROM stat_sample WHERE ts >= ? AND ts < ? ORDER BY server_id, ts",
        (start - carry, start + BUCKET_SECONDS)).fetchall()
    grouped: dict[int, list[Sample]] = defaultdict(list)
    for server_id, ts, state, online, max_ in rows:
        grouped[server_id].append(Sample(ts, state, online, max_))
    return grouped


def _fold(conn: sqlite3.Connection, server_id: int, start: int, mean: float, tz: tzinfo) -> None:
    """Adds one bucket's mean to the grid cell for its local weekday and quarter-hour."""
    local = datetime.fromtimestamp(start, tz)
    weekday = local.weekday()
    slot = local.hour * 4 + local.minute // 15
    conn.execute(
        "INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, ?, ?, ?, 1) "
        "ON CONFLICT (server_id, weekday, slot) DO UPDATE SET sum = sum + excluded.sum, n = n + 1",
        (server_id, weekday, slot, mean))


def _floor(ts: int) -> int:
    return ts - ts % BUCKET_SECONDS
