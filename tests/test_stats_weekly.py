# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The weekly report job (stats Task 8): once per week, claimed before it publishes, never raises. Real database; the
clock is a stub and the chat and sinks are fakes."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from lamppost.domain import cards
from lamppost.jobs import stats_jobs
from lamppost.jobs.stats_jobs import StatsSweep, WeeklyReportJob
from lamppost.logs import FIELDS_ATTR
from lamppost.ports import Notice, PlaceRef
from lamppost.stats.report import SUFFICIENT_FOLDS, cell_values
from lamppost.stats.reader import SqliteStatsReader
from lamppost.stats.schedule import parse_weekly_at
from lamppost.stats.template import parse_template
from lamppost.store.db import Database
from lamppost.views import WeeklyReport
from tests.fake_chat import FakeChatAdapter

UTC_ZONE = ZoneInfo("UTC")
BLOCKS = parse_template("02:00,08:00,15:00-24:00/15m")
SPEC = parse_weekly_at("MON 09:00")
PLACE = PlaceRef("fake", "9001")
CARRY = 180
MONDAY_0900 = int(datetime(2026, 11, 30, 9, 0, tzinfo=UTC).timestamp())
NEXT_MONDAY_0900 = MONDAY_0900 + 7 * 86400
SEVEN_DAYS_START = int(datetime(2026, 11, 23, tzinfo=UTC).timestamp())
MONDAY_MIDNIGHT = MONDAY_0900 - 9 * 3600


class Clock:
    def __init__(self, now: int) -> None:
        self.now = now

    def __call__(self) -> float:
        return float(self.now)


class FakeReportSink:
    """Records each call. Returns the count it was given, or `result`, or raises `raises`."""

    def __init__(self, *, result: int | None = None, raises: Exception | None = None) -> None:
        self.calls: list[list[WeeklyReport]] = []
        self._result = result
        self._raises = raises

    async def publish_weekly(self, reports: Sequence[WeeklyReport]) -> int:
        self.calls.append(list(reports))
        if self._raises is not None:
            raise self._raises
        return len(reports) if self._result is None else self._result


class AnnounceRaises(FakeChatAdapter):
    async def announce(self, place: PlaceRef, notice: Notice) -> Any:
        raise NotImplementedError("announce is not used yet")


async def make_live_server(db: Database, slug: str) -> int:
    def create(conn: Any) -> int:
        card_id = cards.create_card(conn, slug=slug, title=slug.title(), author_id="1000", now=1000)
        cards.set_state(conn, card_id, "live", 1000)
        cards.set_probe(conn, card_id, cards.ProbeRef("minecraft", "alpha-host", 25565))
        return card_id

    return await db.run(create)


async def add_minutes(db: Database, server_id: int, start: int, end: int, online: Any) -> None:
    """One `up` sample per minute from `start` (inclusive) to `end` (exclusive); `online(ts)` gives the count."""
    rows = [(server_id, ts, "up", online(ts), online(ts) + 2) for ts in range(start, end, 60)]

    def add(conn: Any) -> None:
        conn.executemany("INSERT INTO stat_sample (server_id, ts, state, online, max) VALUES (?, ?, ?, ?, ?)", rows)

    await db.run(add)


def steady(count: int) -> Any:
    return lambda _ts: count


def by_hour(even: int, odd: int) -> Any:
    return lambda ts: even if (ts // 3600) % 2 == 0 else odd


async def sweep_at(db: Database, now: int) -> None:
    await StatsSweep(db=db, clock=Clock(now), carry_seconds=CARRY, tz=UTC_ZONE).run()


async def week_world(db: Database) -> tuple[int, int]:
    """Two live servers with a full week of samples (Mon 23 Nov to Sun 29 Nov), swept before the Monday run."""
    alpha = await make_live_server(db, "alpha")
    beta = await make_live_server(db, "beta")
    await add_minutes(db, alpha, SEVEN_DAYS_START, MONDAY_MIDNIGHT, steady(2))
    await add_minutes(db, beta, SEVEN_DAYS_START, MONDAY_MIDNIGHT, by_hour(6, 1))
    await sweep_at(db, MONDAY_MIDNIGHT + 5 * 60)
    return alpha, beta


def make_job(db: Database, *, sinks: Sequence[Any], chats: Sequence[Any], clock: Clock,
             place: PlaceRef | None = PLACE) -> WeeklyReportJob:
    return WeeklyReportJob(db=db, sinks=sinks, chats=chats, announce_place=place, spec=SPEC, tz=UTC_ZONE,
                           blocks=BLOCKS, clock=clock)


async def grid_of(db: Database, server_id: int) -> Any:
    return await db.run(lambda c: SqliteStatsReader(c, tz=UTC_ZONE, blocks=BLOCKS, now=MONDAY_0900).grid(server_id))


async def claims(db: Database) -> list[tuple[Any, ...]]:
    return await db.run(lambda c: c.execute("SELECT week_start, claimed_at, done_at FROM stat_report").fetchall())


async def test_the_monday_run_delivers_one_call_with_two_reports_and_one_announcement(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    alpha, beta = await week_world(db)
    sink, chat = FakeReportSink(), FakeChatAdapter()
    job = make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900))

    await job.run()

    assert len(sink.calls) == 1
    reports = sink.calls[0]
    assert [r.server_id for r in reports] == [alpha, beta]
    assert all(r.insufficient_data is False for r in reports)
    for report in reports:
        grid = await grid_of(db, report.server_id)
        assert report.cells == cell_values(grid, BLOCKS)
    assert chat.announced == [(PLACE, Notice("weekly_stats_updated", counts={"servers": 2}))]
    assert await claims(db) == [("2026-11-30", MONDAY_0900, MONDAY_0900)]


async def test_repeat_runs_and_restarts_never_post_the_week_twice(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    sink, chat = FakeReportSink(), FakeChatAdapter()

    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900)).run()
    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900 + 5 * 60)).run()
    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900 + 10 * 60)).run()    # a restart
    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900 + 20 * 60)).run()    # a kick
    assert len(sink.calls) == 1
    assert len(chat.announced) == 1

    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(NEXT_MONDAY_0900)).run()
    assert len(sink.calls) == 2
    assert len(chat.announced) == 2


async def test_a_run_before_the_scheduled_time_delivers_nothing(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    sink, chat = FakeReportSink(), FakeChatAdapter()
    job = make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900 - 60))

    await job.run()

    assert sink.calls == [] and chat.announced == []
    assert await claims(db) == []
    assert job.due == MONDAY_0900


async def test_due_is_this_weeks_run_until_it_is_claimed_and_then_next_weeks(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    job = make_job(db, sinks=[FakeReportSink()], chats=[FakeChatAdapter()], clock=Clock(MONDAY_0900))

    await job.run()

    assert job.due == NEXT_MONDAY_0900


async def test_three_days_of_samples_flag_every_report_insufficient(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_live_server(db, "newcomer")
    three_days_start = MONDAY_MIDNIGHT - 3 * 86400
    await add_minutes(db, server, three_days_start, MONDAY_MIDNIGHT, steady(3))
    await sweep_at(db, MONDAY_MIDNIGHT + 5 * 60)
    sink = FakeReportSink()

    await make_job(db, sinks=[sink], chats=[FakeChatAdapter()], clock=Clock(MONDAY_0900)).run()

    assert len(sink.calls) == 1 and len(sink.calls[0]) == 1
    assert sink.calls[0][0].insufficient_data is True
    folds = await db.run(lambda c: c.execute("SELECT sum(n) FROM stat_grid").fetchone()[0])
    assert folds < SUFFICIENT_FOLDS


async def test_a_raising_sink_does_not_stop_the_others_and_the_week_is_still_done(
        tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    broken, good = FakeReportSink(raises=RuntimeError("boom")), FakeReportSink()
    chat = FakeChatAdapter()
    caplog.set_level(logging.WARNING)

    await make_job(db, sinks=[broken, good], chats=[chat], clock=Clock(MONDAY_0900)).run()

    assert len(good.calls) == 1
    assert chat.announced == [(PLACE, Notice("weekly_stats_updated", counts={"servers": 2}))]
    failed = [r for r in caplog.records if r.getMessage() == "weekly_report_sink_failed"]
    assert len(failed) == 1 and getattr(failed[0], FIELDS_ATTR) == {"reason": "RuntimeError"}
    assert (await claims(db))[0][2] == MONDAY_0900


async def test_no_announcement_when_every_sink_shows_nothing(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    chat = FakeChatAdapter()
    sinks = [FakeReportSink(result=0), FakeReportSink(raises=RuntimeError("boom"))]

    await make_job(db, sinks=sinks, chats=[chat], clock=Clock(MONDAY_0900)).run()

    assert chat.announced == []
    assert (await claims(db))[0][2] == MONDAY_0900


async def test_with_no_sinks_nothing_is_published_or_announced(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    chat = FakeChatAdapter()

    await make_job(db, sinks=(), chats=[chat], clock=Clock(MONDAY_0900)).run()

    assert chat.announced == []
    assert (await claims(db))[0][2] == MONDAY_0900


async def test_a_failing_announce_is_logged_and_the_run_completes(tmp_path: Path,
                                                                 caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    caplog.set_level(logging.WARNING)

    await make_job(db, sinks=[FakeReportSink()], chats=[AnnounceRaises()], clock=Clock(MONDAY_0900)).run()

    assert (await claims(db))[0][2] == MONDAY_0900
    failed = [r for r in caplog.records if r.getMessage() == "weekly_announce_failed"]
    assert len(failed) == 1 and getattr(failed[0], FIELDS_ATTR) == {"reason": "NotImplementedError"}


def claim_spy(monkeypatch: pytest.MonkeyPatch, fail_first: int = 0) -> list[int]:
    """Wraps the weekly claim: records the time of each call and raises for the first `fail_first` calls."""
    original = stats_jobs._claim
    calls: list[int] = []

    def claim(conn: Any, week_start: str, now: int) -> bool:
        calls.append(now)
        if len(calls) <= fail_first:
            raise RuntimeError("detail that must not be logged")
        return original(conn, week_start, now)

    monkeypatch.setattr(stats_jobs, "_claim", claim)
    return calls


async def test_a_failed_claim_publishes_nothing_and_the_next_tick_publishes_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    claim_spy(monkeypatch, fail_first=1)
    caplog.set_level(logging.WARNING)
    sink, chat = FakeReportSink(), FakeChatAdapter()
    clock = Clock(MONDAY_0900)
    job = make_job(db, sinks=[sink], chats=[chat], clock=clock)

    await job.run()

    failed = [r for r in caplog.records if r.getMessage() == "weekly_report_failed"]
    assert len(failed) == 1 and getattr(failed[0], FIELDS_ATTR) == {"reason": "RuntimeError"}
    assert sink.calls == [] and chat.announced == []
    assert await claims(db) == []
    assert job.due == MONDAY_0900   # still unclaimed, so still due: the next tick retries

    clock.now = MONDAY_0900 + 5 * 60
    await job.run()

    assert len(sink.calls) == 1 and len(chat.announced) == 1
    assert await claims(db) == [("2026-11-30", MONDAY_0900 + 5 * 60, MONDAY_0900 + 5 * 60)]
    assert job.due == NEXT_MONDAY_0900


async def test_a_failure_after_the_claim_is_logged_and_the_week_is_not_retried(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    original_finish = stats_jobs._finish

    def finish_fails(conn: Any, week_start: str, now: int) -> None:
        raise RuntimeError("detail that must not be logged")

    monkeypatch.setattr(stats_jobs, "_finish", finish_fails)
    caplog.set_level(logging.WARNING)
    sink = FakeReportSink()
    clock = Clock(MONDAY_0900)
    job = make_job(db, sinks=[sink], chats=[FakeChatAdapter()], clock=clock)

    await job.run()
    assert job.due == NEXT_MONDAY_0900   # claimed, so not due again this week: no claim on the next ticks
    monkeypatch.setattr(stats_jobs, "_finish", original_finish)
    clock.now = MONDAY_0900 + 5 * 60
    await job.run()

    failed = [r for r in caplog.records if r.getMessage() == "weekly_report_failed"]
    assert len(failed) == 1 and getattr(failed[0], FIELDS_ATTR) == {"reason": "RuntimeError"}
    assert len(sink.calls) == 1
    assert await claims(db) == [("2026-11-30", MONDAY_0900, None)]
    assert job.due == NEXT_MONDAY_0900


async def test_once_claimed_the_week_is_not_touched_again_by_later_runs_or_a_restart(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    calls = claim_spy(monkeypatch)
    sink, chat = FakeReportSink(), FakeChatAdapter()
    clock = Clock(MONDAY_0900)
    job = make_job(db, sinks=[sink], chats=[chat], clock=clock)

    await job.run()
    clock.now = MONDAY_0900 + 5 * 60
    await job.run()
    clock.now = MONDAY_0900 + 20 * 60
    await job.run()    # a kick
    assert calls == [MONDAY_0900]
    assert job.due == NEXT_MONDAY_0900

    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900 + 10 * 60)).run()    # a restart
    assert len(calls) == 2
    assert len(sink.calls) == 1 and len(chat.announced) == 1


def add_servers_that_are_not_reported(conn: Any) -> list[int]:
    """A live server with no probe, an archived server with a probe and a draft with a probe, each with a grid row."""
    no_probe = cards.create_card(conn, slug="no-probe", title="No probe", author_id="1000", now=1000)
    cards.set_state(conn, no_probe, "live", 1000)
    archived = cards.create_card(conn, slug="archived", title="Archived", author_id="1000", now=1000)
    cards.set_probe(conn, archived, cards.ProbeRef("minecraft", "gamma-host", 25565))
    cards.set_state(conn, archived, "archived", 1000)
    draft = cards.create_card(conn, slug="draft", title="Draft", author_id="1000", now=1000)
    cards.set_probe(conn, draft, cards.ProbeRef("minecraft", "delta-host", 25565))
    ids = [no_probe, archived, draft]
    conn.executemany("INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, 0, 40, 5.0, 1)",
                     [(server_id,) for server_id in ids])
    return ids


async def test_only_live_servers_with_a_probe_are_in_the_report(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    alpha, beta = await week_world(db)
    await db.run(add_servers_that_are_not_reported)
    sink = FakeReportSink()

    await make_job(db, sinks=[sink], chats=[FakeChatAdapter()], clock=Clock(MONDAY_0900)).run()

    assert [[report.server_id for report in reports] for reports in sink.calls] == [[alpha, beta]]


async def test_with_no_announce_place_a_publishing_sink_is_still_delivered_and_nothing_is_announced(
        tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await week_world(db)
    sink, chat = FakeReportSink(), FakeChatAdapter()

    await make_job(db, sinks=[sink], chats=[chat], clock=Clock(MONDAY_0900), place=None).run()

    assert len(sink.calls) == 1
    assert chat.announced == []
    assert await claims(db) == [("2026-11-30", MONDAY_0900, MONDAY_0900)]


async def test_a_week_of_hourly_sweeps_and_runs_delivers_each_week_once(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    alpha = await make_live_server(db, "alpha")
    beta = await make_live_server(db, "beta")
    clock = Clock(SEVEN_DAYS_START)
    sweeper = StatsSweep(db=db, clock=clock, carry_seconds=CARRY, tz=UTC_ZONE)
    sink, chat = FakeReportSink(), FakeChatAdapter()
    job = make_job(db, sinks=[sink], chats=[chat], clock=clock)

    hour = SEVEN_DAYS_START
    while hour < MONDAY_0900 + 3600:
        await add_minutes(db, alpha, hour, hour + 3600, steady(2))
        await add_minutes(db, beta, hour, hour + 3600, by_hour(6, 1))
        clock.now = hour + 3600
        await sweeper.run()
        await job.run()
        hour += 3600

    # The week of 23 Nov is claimed at its own 09:00, with nine hours of samples; the week of 30 Nov has the full week.
    nov_23_0900 = SEVEN_DAYS_START + 9 * 3600
    assert [sink_call[0].week_start for sink_call in sink.calls] == ["2026-11-23", "2026-11-30"]
    assert [report.server_id for report in sink.calls[1]] == [alpha, beta]
    assert all(report.insufficient_data is False for report in sink.calls[1])
    assert chat.announced == [(PLACE, Notice("weekly_stats_updated", counts={"servers": 2}))] * 2
    assert await claims(db) == [("2026-11-23", nov_23_0900, nov_23_0900), ("2026-11-30", MONDAY_0900, MONDAY_0900)]
