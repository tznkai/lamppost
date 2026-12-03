# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read access to the stats tables for outputs: plain SQL over one connection, synchronous, so a web applet can use it
over its read-only connection. Time and zone come in through the constructor; nothing here reads the clock."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta, tzinfo

from lamppost.ports import ServerSummary
from lamppost.stats.report import Grid, GridCell, build_report
from lamppost.stats.template import SLOTS, Block
from lamppost.stats.timeline import BucketStats
from lamppost.views import WeeklyReport

WINDOW_SECONDS = 14 * 86400
_WEEKDAYS = 7


class SqliteStatsReader:
    def __init__(self, conn: sqlite3.Connection, *, tz: tzinfo, blocks: Sequence[Block], now: int) -> None:
        self._conn = conn
        self._tz = tz
        self._blocks = tuple(blocks)
        self._now = now

    def servers(self) -> list[ServerSummary]:
        """Live and archived servers that have a probe or any stats rows. The kind is the probe's, never its host."""
        rows = self._conn.execute(
            "SELECT c.id, c.title, COALESCE(p.kind, '') FROM cards c LEFT JOIN card_probe p ON p.card_id = c.id "
            "WHERE c.state IN ('live', 'archived') AND ("
            "  p.card_id IS NOT NULL"
            "  OR EXISTS (SELECT 1 FROM stat_sample s WHERE s.server_id = c.id)"
            "  OR EXISTS (SELECT 1 FROM stat_bucket b WHERE b.server_id = c.id)"
            "  OR EXISTS (SELECT 1 FROM stat_grid g WHERE g.server_id = c.id)) "
            "ORDER BY c.id").fetchall()
        return [ServerSummary(id=server_id, title=title, kind=kind) for server_id, title, kind in rows]

    def buckets(self, server_id: int, since: int, until: int) -> list[BucketStats]:
        """Buckets starting in [since, until). The window is clamped to the last 14 days before `until`."""
        start = max(since, until - WINDOW_SECONDS)
        rows = self._conn.execute(
            "SELECT start_ts, min, max, mean, median, observed_s, capacity FROM stat_bucket "
            "WHERE server_id = ? AND start_ts >= ? AND start_ts < ? ORDER BY start_ts",
            (server_id, start, until)).fetchall()
        return [BucketStats(start_ts=start_ts, min=low, max=high, mean=mean, median=median, observed_s=observed,
                            capacity=capacity)
                for start_ts, low, high, mean, median, observed, capacity in rows]

    def grid(self, server_id: int) -> Grid:
        cells: list[list[GridCell | None]] = [[None] * SLOTS for _ in range(_WEEKDAYS)]
        for weekday, slot, total, n in self._conn.execute(
                "SELECT weekday, slot, sum, n FROM stat_grid WHERE server_id = ?", (server_id,)).fetchall():
            cells[weekday][slot] = GridCell(sum=total, n=n)
        return tuple(tuple(row) for row in cells)

    def report(self, server_id: int) -> WeeklyReport:
        """The current local week's report. Raises LookupError for a server that does not exist."""
        row = self._conn.execute("SELECT title FROM cards WHERE id = ?", (server_id,)).fetchone()
        if row is None:
            raise LookupError("no such server")
        local_day = datetime.fromtimestamp(self._now, self._tz).date()
        monday = local_day - timedelta(days=local_day.weekday())
        recent = self.buckets(server_id, self._now - WINDOW_SECONDS, self._now)
        return build_report(server_id=server_id, title=row[0], week_start=monday.isoformat(),
                            grid=self.grid(server_id), blocks=self._blocks, recent=recent)
