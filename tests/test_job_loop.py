# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The core due-time loop: the wait arithmetic, and the tick loop around it."""

from __future__ import annotations

import asyncio

import pytest

from lamppost.jobs.loop import next_wait, run_ticks

INTERVAL = 60.0


# next_wait ----------------------------------------------------------------------------------------------

def test_no_dues_waits_the_full_interval() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[]) == INTERVAL


def test_a_future_due_sooner_than_the_interval_gives_the_difference() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[1010.0]) == pytest.approx(10.0)


def test_a_due_passed_after_the_tick_started_gives_zero() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[995.0]) == 0.0


def test_a_due_at_or_before_the_tick_start_is_ignored() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[990.0]) == INTERVAL
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[985.0]) == INTERVAL


def test_none_entries_are_skipped() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[None, 1005.0, None]) == pytest.approx(5.0)


def test_the_soonest_of_several_dues_wins() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0,
                     dues=[1030.0, 1020.0, None]) == pytest.approx(20.0)


def test_a_due_beyond_the_interval_is_capped_at_the_interval() -> None:
    assert next_wait(now=1000.0, interval=INTERVAL, tick_started=990.0, dues=[5000.0]) == INTERVAL


# run_ticks ----------------------------------------------------------------------------------------------

async def test_a_kick_during_a_tick_causes_an_immediate_second_tick() -> None:
    kick = asyncio.Event()
    starts: list[float] = []
    loop = asyncio.get_running_loop()

    async def tick() -> None:
        starts.append(loop.time())
        if len(starts) == 1:
            kick.set()
        elif len(starts) == 2:
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await run_ticks(tick=tick, kick=kick, wait_timeout=lambda: 30.0, on_tick_error=lambda exc: None)

    assert len(starts) == 2
    assert starts[1] - starts[0] < 1.0       # no 30 s wait: the kick ended the first wait at once


async def test_a_tick_that_raises_is_reported_and_the_loop_keeps_ticking() -> None:
    kick = asyncio.Event()
    calls = 0
    reported: list[str] = []

    async def tick() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("boom")
        if calls == 3:
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await run_ticks(tick=tick, kick=kick, wait_timeout=lambda: 0.01,
                        on_tick_error=lambda exc: reported.append(type(exc).__name__))

    assert calls == 3
    assert reported == ["ValueError"]


async def test_cancelling_the_loop_propagates_cancellation() -> None:
    kick = asyncio.Event()
    started = asyncio.Event()

    async def tick() -> None:
        started.set()

    task = asyncio.create_task(run_ticks(tick=tick, kick=kick, wait_timeout=lambda: 0.01,
                                         on_tick_error=lambda exc: None))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_cancelled_tick_is_not_reported_as_a_tick_error() -> None:
    kick = asyncio.Event()
    reported: list[BaseException] = []

    async def tick() -> None:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await run_ticks(tick=tick, kick=kick, wait_timeout=lambda: 0.01, on_tick_error=reported.append)

    assert reported == []
