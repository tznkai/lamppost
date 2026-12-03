# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The timed stats sweep, run on every poller tick right after the server tick, so this tick's samples are swept first.

`run` never raises: a failed sweep is logged with its exception type and the loop goes on. `due` is the next bucket close
the poller's wait should end at, read from the watermark after each run, or None while no sample exists."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import tzinfo
from typing import Any

from lamppost.logs import log_event
from lamppost.stats.sweep import SWEEP_GRACE_SECONDS, sweep, watermark
from lamppost.stats.timeline import BUCKET_SECONDS
from lamppost.store.db import Database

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
            log_event(log, "stats_swept", count=result.buckets)
        try:
            self._due = await self._db.run(_due_tx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no wake-up is kept when none can be read: the poll interval still runs
            self._due = None
            log_event(log, "stats_sweep_failed", level=logging.WARNING, reason=type(exc).__name__)
