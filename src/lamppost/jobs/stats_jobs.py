# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The timed stats sweep, run on every poller tick right after the server tick, so this tick's samples are swept first.

`run` never raises: a failed sweep is logged with its exception type and the loop goes on. `due` is the next bucket close
the poller's wait should end at, read from the watermark after each run, or None while no sample exists.

`WeeklyReportJob` is the same kind of job, once per week: it claims the week in `stat_report` before it publishes, so a
restart or a kick never posts it twice."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Sequence
from datetime import date, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from lamppost.logs import log_event
from lamppost.ports import ChatAdapter, Notice, PlaceRef, ReportSink
from lamppost.stats.reader import SqliteStatsReader
from lamppost.stats.schedule import WeeklyAt, current_week, scheduled_instant
from lamppost.stats.sweep import SWEEP_GRACE_SECONDS, sweep, watermark
from lamppost.stats.template import Block
from lamppost.stats.timeline import BUCKET_SECONDS
from lamppost.store.db import Database
from lamppost.views import WeeklyReport

log = logging.getLogger(__name__)


def _due_tx(conn: Any) -> float | None:
    if conn.execute("SELECT 1 FROM stat_sample LIMIT 1").fetchone() is None:
        return None
    value = watermark(conn)
    return None if value is None else float(value + BUCKET_SECONDS + SWEEP_GRACE_SECONDS)


class StatsSweep:
    def __init__(self, *, db: Database, clock: Callable[[], float], carry_seconds: int, tz: tzinfo) -> None:
        self._db = db
        self._clock = clock
        self._carry = carry_seconds
        self._tz = tz
        self._due: float | None = None

    @property
    def due(self) -> float | None:
        """The next bucket close the wait should end at, or None while there is nothing to sweep."""
        return self._due

    async def run(self) -> None:
        now = int(self._clock())
        try:
            result = await self._db.run(lambda c: sweep(c, now=now, carry=self._carry, tz=self._tz))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed sweep is logged; the loop and the poller keep running
            log_event(log, "stats_sweep_failed", level=logging.WARNING, reason=type(exc).__name__)
        else:
            if result.buckets:   # a run that stores no bucket logs nothing: the poller's tick runs every few seconds
                log_event(log, "stats_swept", count=result.buckets)
        try:
            self._due = await self._db.run(_due_tx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no wake-up is kept when none can be read: the poll interval still runs
            self._due = None
            log_event(log, "stats_sweep_failed", level=logging.WARNING, reason=type(exc).__name__)


def _claim(conn: sqlite3.Connection, week_start: str, now: int) -> bool:
    """Claims the week. True for the one caller that inserts the row; every later caller finds it and gets False."""
    cursor = conn.execute("INSERT OR IGNORE INTO stat_report (week_start, claimed_at) VALUES (?, ?)", (week_start, now))
    return cursor.rowcount == 1


def _finish(conn: sqlite3.Connection, week_start: str, now: int) -> None:
    conn.execute("UPDATE stat_report SET done_at = ? WHERE week_start = ?", (now, week_start))


def _reports(conn: sqlite3.Connection, now: int, tz: tzinfo, blocks: Sequence[Block]) -> list[WeeklyReport]:
    """One report per live server with a probe, in id order."""
    reader = SqliteStatsReader(conn, tz=tz, blocks=blocks, now=now)
    ids = [row[0] for row in conn.execute(
        "SELECT c.id FROM cards c JOIN card_probe p ON p.card_id = c.id WHERE c.state = 'live' ORDER BY c.id").fetchall()]
    return [reader.report(server_id) for server_id in ids]


class WeeklyReportJob:
    """Builds and publishes the weekly report once per week, at the scheduled local time. Each run claims the week first
    (`stat_report`). A failed claim publishes nothing and is retried on the next tick; a failure after the claim leaves
    the week claimed and skipped, so it is never posted twice. Every sink publishes the reports it can; the announcement
    goes to each chat only when some report was shown. `run` never raises, and `due` is the scheduled time of this week
    while the week is unclaimed (a failed claim keeps it due), else the next week's."""

    def __init__(self, db: Database, *, sinks: Sequence[ReportSink], chats: Sequence[ChatAdapter],
                 announce_place: PlaceRef | None, spec: WeeklyAt, tz: ZoneInfo, blocks: Sequence[Block],
                 clock: Callable[[], float]) -> None:
        self._db = db
        self._sinks = tuple(sinks)
        self._chats = tuple(chats)
        self._announce_place = announce_place
        self._spec = spec
        self._tz = tz
        self._blocks = tuple(blocks)
        self._clock = clock
        self._due: float | None = None

    @property
    def due(self) -> float | None:
        """The scheduled time of this week's run while it is unclaimed (at or before now after a failed claim, so the next
        tick retries it), else next week's; None before the first run."""
        return self._due

    async def run(self) -> None:
        now = int(self._clock())
        if self._due is not None and now < self._due:
            return   # nothing is due: no database write until the scheduled time
        week_start, at = current_week(now, self._spec, self._tz)
        if now < at:
            self._due = float(at)
            return
        try:
            claimed = await self._db.run(lambda c: _claim(c, week_start, now))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed claim publishes nothing; the loop and the poller keep running
            log_event(log, "weekly_report_failed", level=logging.WARNING, reason=type(exc).__name__)
            self._due = float(at)   # still unclaimed, so it stays due: the next tick retries the claim
            return
        if claimed:
            try:
                await self._publish(week_start, now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - claimed and not retried: a second post would be worse than a gap
                log_event(log, "weekly_report_failed", level=logging.WARNING, reason=type(exc).__name__)
        self._due = float(self._next_at(week_start))

    async def _publish(self, week_start: str, now: int) -> None:
        reports = await self._db.run(lambda c: _reports(c, now, self._tz, self._blocks))
        published = 0
        for sink in self._sinks:
            try:
                published += await sink.publish_weekly(reports)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one sink's failure does not stop the others
                log_event(log, "weekly_report_sink_failed", level=logging.WARNING, reason=type(exc).__name__)
        if self._announce_place is not None and published > 0:
            notice = Notice("weekly_stats_updated", counts={"servers": len(reports)})
            for chat in self._chats:
                try:
                    await chat.announce(self._announce_place, notice)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a failed announcement does not undo the report
                    log_event(log, "weekly_announce_failed", level=logging.WARNING, reason=type(exc).__name__)
        await self._db.run(lambda c: _finish(c, week_start, now))
        log_event(log, "weekly_report_published", count=published)

    def _next_at(self, week_start: str) -> int:
        next_monday = date.fromisoformat(week_start) + timedelta(days=7)
        return scheduled_instant(next_monday, self._spec, self._tz)
