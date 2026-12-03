# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sweep and the fold (stats Task 5): buckets from raw samples, folded once into the grid by local weekday and
quarter-hour, with a 60 s grace before a bucket closes. Real database; Europe/Berlin cases follow the DST rules."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from lamppost.domain import cards
from lamppost.jobs.stats_jobs import StatsSweep
from lamppost.logs import FIELDS_ATTR
from lamppost.stats.sweep import sweep
from lamppost.stats.timeline import Sample, bucket
from lamppost.store.db import Database

UTC_ZONE = ZoneInfo("UTC")
BERLIN = ZoneInfo("Europe/Berlin")
CARRY = 180


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp())


async def make_server(db: Database, slug: str) -> int:
    return await db.run(lambda c: cards.create_card(c, slug=slug, title=slug.title(), author_id="1000", now=1000))


async def add_samples(db: Database, server_id: int, rows: list[tuple[int, str, int | None, int | None]]) -> None:
    def add(conn: Any) -> None:
        conn.executemany("INSERT INTO stat_sample (server_id, ts, state, online, max) VALUES (?, ?, ?, ?, ?)",
                         [(server_id, ts, state, online, mx) for ts, state, online, mx in rows])

    await db.run(add)


async def set_watermark(db: Database, value: int | None) -> None:
    await db.run(lambda c: c.execute("UPDATE stat_sweep SET watermark_ts = ? WHERE id = 1", (value,)))


async def sweep_at(db: Database, now: int, *, carry: int = CARRY, tz: ZoneInfo = UTC_ZONE) -> Any:
    return await db.run(lambda c: sweep(c, now=now, carry=carry, tz=tz))


async def bucket_rows(db: Database, server_id: int) -> list[tuple[Any, ...]]:
    return await db.run(lambda c: c.execute(
        "SELECT start_ts, min, max, mean, median, observed_s, capacity FROM stat_bucket WHERE server_id = ? "
        "ORDER BY start_ts", (server_id,)).fetchall())


async def grid_cells(db: Database, server_id: int) -> dict[tuple[int, int], tuple[float, int]]:
    rows = await db.run(lambda c: c.execute(
        "SELECT weekday, slot, sum, n FROM stat_grid WHERE server_id = ?", (server_id,)).fetchall())
    return {(weekday, slot): (total, n) for weekday, slot, total, n in rows}


async def test_a_bucket_holds_the_time_weighted_statistics_of_irregular_samples(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)
    raw = [(s + 100, "up", 4, 8), (s + 500, "up", 6, 10), (s + 650, "failed", None, None), (s + 700, "up", 2, 10)]
    await add_samples(db, server, raw)

    await sweep_at(db, s + 900 + 60)

    # Hand-worked: three 180 s holds of 4, 6 and 2 (the failed sample holds nothing), observed 540 s, mean 4.0,
    # median 4 (the lower weighted median), min 2, max 6, and capacity 10 (the largest max among the holds).
    assert await bucket_rows(db, server) == [(s, 2, 6, 4.0, 4.0, 540, 10)]
    expected = bucket([Sample(ts, state, online, mx) for ts, state, online, mx in raw], s, CARRY)
    assert expected is not None and expected.observed_s == 540 and expected.median == 4.0


async def test_a_bucket_with_only_failed_samples_gets_no_row_and_no_fold(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)
    await add_samples(db, server, [(s + 10, "failed", None, None), (s + 300, "failed", None, None)])

    result = await sweep_at(db, s + 900 + 60)

    assert await bucket_rows(db, server) == []
    assert await grid_cells(db, server) == {}
    assert (result.buckets, result.folded) == (0, 0)


async def test_a_bucket_under_450_observed_seconds_is_stored_but_not_folded(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    short = await make_server(db, "short")
    exact = await make_server(db, "exact")
    s = utc(2026, 11, 30, 13, 15)
    await add_samples(db, short, [(s + 451, "up", 1, 1)])   # holds for 449 s before the bucket closes
    await add_samples(db, exact, [(s + 450, "up", 1, 1)])   # holds for exactly 450 s

    await sweep_at(db, s + 900 + 60, carry=450)

    [(_, _, _, _, _, short_observed, _)] = await bucket_rows(db, short)
    assert short_observed == 449
    assert await grid_cells(db, short) == {}
    [(_, _, _, _, _, exact_observed, _)] = await bucket_rows(db, exact)
    assert exact_observed == 450
    assert sum(n for _, n in (await grid_cells(db, exact)).values()) == 1


async def test_a_bucket_closes_only_after_the_sixty_second_grace(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)
    await add_samples(db, server, [(s, "up", 2, 2)])

    await sweep_at(db, s + 900 + 59, carry=900)
    assert await bucket_rows(db, server) == []

    await sweep_at(db, s + 900 + 60, carry=900)
    assert [row[0] for row in await bucket_rows(db, server)] == [s]


async def test_a_sweep_over_three_hours_creates_twelve_buckets_once_and_never_double_folds(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    start = utc(2026, 11, 30, 12, 0)
    await add_samples(db, server, [(start + step, "up", 3, 5) for step in range(0, 3 * 3600, 300)])
    await set_watermark(db, start)
    now = start + 3 * 3600 + 900 + 60

    first = await sweep_at(db, now)
    assert first.buckets == 12
    rows_after_first = await bucket_rows(db, server)
    cells_after_first = await grid_cells(db, server)
    assert len(rows_after_first) == 12
    assert sum(n for _, n in cells_after_first.values()) == 12

    second = await sweep_at(db, now)
    assert (second.buckets, second.folded) == (0, 0)
    assert await bucket_rows(db, server) == rows_after_first
    assert await grid_cells(db, server) == cells_after_first

    await set_watermark(db, start + 3 * 3600 - 3600)   # the watermark goes back an hour
    third = await sweep_at(db, now)
    assert (third.buckets, third.folded) == (0, 0)
    assert await bucket_rows(db, server) == rows_after_first
    assert await grid_cells(db, server) == cells_after_first


async def test_a_fold_lands_in_the_local_weekday_and_quarter_hour_in_berlin(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)   # a Monday; 14:15 in Berlin, which is slot 57
    await add_samples(db, server, [(s, "up", 5, 5)])

    await sweep_at(db, s + 900 + 60, carry=900, tz=BERLIN)

    assert await grid_cells(db, server) == {(0, 57): (5.0, 1)}


async def test_the_repeated_dst_hour_folds_both_occurrences_into_the_same_cells(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    first = utc(2026, 10, 25, 0, 0)   # 02:00 CEST in Berlin, the first 02:00
    await add_samples(db, server, [(first + step * 900, "up", 1, 1) for step in range(9)])   # through 02:00 UTC

    # 02:01 closes the 01:45 bucket and leaves the 02:00 bucket, which holds only the terminating sample, open.
    await sweep_at(db, utc(2026, 10, 25, 2, 1), carry=900, tz=BERLIN)

    # Eight buckets: four in the first 02:00-03:00 hour, four in the repeated one. Sunday is weekday 6.
    assert await grid_cells(db, server) == {(6, 8): (2.0, 2), (6, 9): (2.0, 2), (6, 10): (2.0, 2), (6, 11): (2.0, 2)}


async def test_the_skipped_dst_hour_never_folds_on_the_spring_forward_day(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    first = utc(2026, 3, 29, 0, 0)
    await add_samples(db, server, [(first + step * 900, "up", 1, 1) for step in range(17)])   # through 04:00 UTC

    await sweep_at(db, utc(2026, 3, 29, 4, 1), carry=900, tz=BERLIN)   # closes 03:45 and leaves 04:00 open

    # 00:00-01:00 UTC is 01:00-02:00 CET (slots 4-7). From 01:00 UTC on it is CEST, so 01:00-04:00 UTC is 03:00-06:00
    # local (slots 12-23). Local 02:00-03:00 (slots 8-11) is skipped that day and gets nothing.
    cells = await grid_cells(db, server)
    assert {slot for weekday, slot in cells if weekday == 6} == set(range(4, 8)) | set(range(12, 24))


async def test_a_server_with_no_samples_gets_no_bucket(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)

    result = await sweep_at(db, s + 2000)

    assert (result.buckets, result.folded) == (0, 0)
    assert await bucket_rows(db, server) == []


async def test_stats_sweep_due_is_none_before_any_sample_then_the_next_closing(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)
    job = StatsSweep(db=db, clock=lambda: float(s + 960), carry_seconds=CARRY, tz=UTC_ZONE)
    assert job.due is None

    await job.run()
    assert job.due is None   # no sample yet, so nothing is due

    await add_samples(db, server, [(s, "up", 1, 1)])
    await job.run()
    # The bucket at s closes at s + 960 and is swept; the watermark is s + 900, so the next close is s + 900 + 960.
    assert job.due == s + 900 + 960


async def test_stats_sweep_run_never_raises_and_logs_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)
    await add_samples(db, server, [(s, "up", 1, 1)])

    def boom(conn: Any, **kwargs: Any) -> Any:
        raise RuntimeError("detail that must not be logged")

    monkeypatch.setattr("lamppost.jobs.stats_jobs.sweep", boom, raising=False)
    caplog.set_level(logging.WARNING)
    job = StatsSweep(db=db, clock=lambda: float(s + 2000), carry_seconds=CARRY, tz=UTC_ZONE)

    await job.run()

    failed = [r for r in caplog.records if r.getMessage() == "stats_sweep_failed"]
    assert len(failed) == 1
    assert getattr(failed[0], FIELDS_ATTR) == {"reason": "RuntimeError"}


async def test_stats_swept_is_logged_only_by_a_run_that_stores_a_bucket(tmp_path: Path,
                                                                        caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "alpha")
    s = utc(2026, 11, 30, 13, 15)
    now = [float(s)]
    caplog.set_level(logging.INFO)
    job = StatsSweep(db=db, clock=lambda: now[0], carry_seconds=CARRY, tz=UTC_ZONE)

    await job.run()    # no sample yet: nothing stored, so nothing logged
    assert [r for r in caplog.records if r.getMessage() == "stats_swept"] == []

    await add_samples(db, server, [(s, "up", 1, 1)])
    now[0] = float(s + 2000)
    await job.run()    # one bucket closes and is stored
    await job.run()    # the same clock again: nothing new to store, so nothing logged
    swept = [r for r in caplog.records if r.getMessage() == "stats_swept"]
    assert len(swept) == 1
    assert getattr(swept[0], FIELDS_ATTR) == {"count": 1}
