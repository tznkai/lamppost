# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The job loop: how long to wait before the next tick, and the forever-loop around the ticks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable


def next_wait(now: float, interval: float, tick_started: float, dues: Iterable[float | None]) -> float:
    """Seconds to wait before the next tick. A due time at or before the last tick start is ignored, since that tick
    already saw it. A due time already passed means 0. Otherwise the soonest due time, capped at `interval`."""
    timeout = float(interval)
    for due in dues:
        if due is None or due <= tick_started:
            continue
        if due <= now:
            return 0.0
        timeout = min(timeout, due - now)
    return timeout


async def run_ticks(*, tick: Callable[[], Awaitable[None]], kick: asyncio.Event,
                    wait_timeout: Callable[[], float],
                    on_tick_error: Callable[[Exception], None]) -> None:
    """Forever: clear the kick, run one tick (an exception goes to on_tick_error and the loop goes on), then wait for
    a kick or the timeout. Cancellation always propagates."""
    while True:
        kick.clear()
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must keep ticking whatever one tick raised
            on_tick_error(exc)
        try:
            await asyncio.wait_for(kick.wait(), wait_timeout())
        except TimeoutError:
            pass
