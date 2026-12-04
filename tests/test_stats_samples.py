# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sample writes from the server tick: one raw sample per evaluation, classified as in `stats/samples.py` `classify`,
written outside the card lock, with a failed write logged by card id only."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from lamppost.domain import cards
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.jobs.server_tick import ServerTick, TickSettings
from lamppost.jobs.stats_jobs import StatsSweep
from lamppost.logs import FIELDS_ATTR
from lamppost.ports import ActorRef, PowerState, ProbeFailed, SurfaceRef
from lamppost.stats.samples import write_sample
from lamppost.stats.timeline import Sample
from lamppost.store.db import Database
from tests.dummy_source import DummyProbe
from tests.fake_chat import FakeChatAdapter

ADMINS = Admins(frozenset({ActorRef("fluxer", "1001")}))
MANAGER = cards.ManagerRef("fake", "srv-1")
PROBE = cards.ProbeRef("dummy", "h.invalid", 27015)
DISTINCTIVE_HOST = "probe-host-zz.invalid"
DISTINCTIVE_TITLE = "Zz Distinct Title"


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeManager:
    kind = "fake"

    def __init__(self, state: PowerState = PowerState.RUNNING) -> None:
        self.state = state

    def validate_ref(self, ref: str) -> str:
        return ref

    async def power_state(self, ref: str) -> PowerState:
        return self.state

    async def next_power_action(self, ref: str, now: Any = None) -> None:
        return None


class FailingProbe:
    kind = "dummy"

    async def probe(self, host: str, port: int, timeout: float) -> ProbeFailed:
        return ProbeFailed("timeout")


class RaisingProbe:
    kind = "dummy"

    async def probe(self, host: str, port: int, timeout: float) -> Any:
        raise RuntimeError("probe library detail")


class CountingProbe:
    kind = "dummy"

    def __init__(self) -> None:
        self.calls = 0

    async def probe(self, host: str, port: int, timeout: float) -> Any:
        self.calls += 1
        return await DummyProbe().probe(host, port, timeout)


class ArchivingProbe:
    """Archives the card while its probe runs, so the card is no longer live when its sample is written."""
    kind = "dummy"

    def __init__(self, db: Database, card_id: int) -> None:
        self._db = db
        self._card_id = card_id

    async def probe(self, host: str, port: int, timeout: float) -> Any:
        await self._db.run(lambda c: cards.set_state(c, self._card_id, "archived", 1000))
        return await DummyProbe().probe(host, port, timeout)


def no_sessions(conn: Any, card: cards.Card, now: int) -> tuple[None, dict[int, None]]:
    return None, {}


def make_tick(db: Database, chat: FakeChatAdapter, clock: Clock, *, power: PowerState = PowerState.RUNNING,
              probe: Any = None) -> ServerTick:
    return ServerTick(
        db=db, managers={"fake": FakeManager(power)}, probes={"dummy": probe or DummyProbe()}, chat=chat,
        locks=CardLocks(), clock=clock,
        settings=TickSettings(poll_concurrency=4, probe_timeout_seconds=3.0, probe_grace_seconds=600,
                              schedule_refresh_seconds=600.0),
        admins=ADMINS, next_sessions=no_sessions)


async def make_card(db: Database, slug: str, *, title: str | None = None,
                    probe: cards.ProbeRef | None = PROBE) -> int:
    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug=slug, title=title or slug.title(), author_id="1000", now=1000)
        cards.set_manager(conn, card_id, MANAGER)
        if probe is not None:
            cards.set_probe(conn, card_id, probe)
        cards.set_state(conn, card_id, "live", 1000)
        return card_id

    return await db.run(make)


async def samples_of(db: Database, card_id: int) -> list[tuple[Any, ...]]:
    return await db.run(lambda c: c.execute(
        "SELECT ts, state, online, max FROM stat_sample WHERE server_id = ? ORDER BY ts", (card_id,)).fetchall())


async def bucket_starts_of(db: Database, card_id: int) -> list[int]:
    rows = await db.run(lambda c: c.execute(
        "SELECT start_ts FROM stat_bucket WHERE server_id = ? ORDER BY start_ts", (card_id,)).fetchall())
    return [row[0] for row in rows]


def server(card_id: int) -> SurfaceRef:
    return SurfaceRef("server", card_id)


async def test_a_running_server_with_a_good_probe_writes_an_up_sample(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    await make_tick(db, FakeChatAdapter(), Clock()).run_once({})

    assert await samples_of(db, card_id) == [(1000, "up", 3, 10)]


@pytest.mark.parametrize("power", [PowerState.OFFLINE, PowerState.SUSPENDED])
async def test_a_stopped_server_writes_an_off_sample_that_counts_zero(tmp_path: Path, power: PowerState) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    await make_tick(db, FakeChatAdapter(), Clock(), power=power).run_once({})

    assert await samples_of(db, card_id) == [(1000, "off", 0, None)]


async def test_a_probe_failure_on_a_running_server_writes_a_failed_sample(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    await make_tick(db, FakeChatAdapter(), Clock(), probe=FailingProbe()).run_once({})

    assert await samples_of(db, card_id) == [(1000, "failed", None, None)]


@pytest.mark.parametrize("power", [PowerState.STARTING, PowerState.STOPPING, PowerState.UNKNOWN])
async def test_a_transitional_manager_state_writes_failed_without_probing(tmp_path: Path, power: PowerState) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")
    probe = CountingProbe()

    await make_tick(db, FakeChatAdapter(), Clock(), power=power, probe=probe).run_once({})

    assert probe.calls == 0
    assert await samples_of(db, card_id) == [(1000, "failed", None, None)]


async def test_an_evaluation_that_raises_writes_a_failed_sample(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    await make_tick(db, FakeChatAdapter(), Clock(), probe=RaisingProbe()).run_once({})

    assert await samples_of(db, card_id) == [(1000, "failed", None, None)]


async def test_a_card_without_a_probe_writes_no_sample_and_no_bucket_after_a_sweep(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    bare_id = await make_card(db, "alpha", probe=None)
    probed_id = await make_card(db, "beta")

    await make_tick(db, FakeChatAdapter(), Clock()).run_once({})
    await StatsSweep(db=db, clock=Clock(2000), carry_seconds=180, tz=ZoneInfo("UTC")).run()

    assert await samples_of(db, bare_id) == []
    assert await bucket_starts_of(db, bare_id) == []
    assert await bucket_starts_of(db, probed_id) == [900]


@pytest.mark.parametrize("state", ["draft", "archived"])
async def test_the_sample_write_adds_no_row_for_a_card_that_is_not_live(tmp_path: Path, state: str) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await db.run(lambda c: cards.create_card(c, slug="alpha", title="Alpha", author_id="1000", now=1000))
    if state == "archived":
        await db.run(lambda c: cards.set_state(c, card_id, "archived", 1000))

    await db.run(lambda c: write_sample(c, card_id, Sample(1000, "up", 3, 10)))

    assert await samples_of(db, card_id) == []


async def test_the_sample_write_adds_its_row_for_a_live_card(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    await db.run(lambda c: write_sample(c, card_id, Sample(1000, "up", 3, 10)))

    assert await samples_of(db, card_id) == [(1000, "up", 3, 10)]


async def test_a_card_archived_between_its_evaluation_and_its_sample_gets_no_sample(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    await make_tick(db, FakeChatAdapter(), Clock(), probe=ArchivingProbe(db, card_id)).run_once({})

    assert (await db.run(lambda c: cards.get_by_id(c, card_id))).state == "archived"
    assert await samples_of(db, card_id) == []


async def test_a_failed_sample_write_is_logged_by_card_id_and_the_card_still_publishes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    card_id = await make_card(db, "alpha")

    def boom(conn: sqlite3.Connection, server_id: int, sample: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("lamppost.jobs.server_tick.write_sample", boom, raising=False)
    caplog.set_level(logging.WARNING)
    chat = FakeChatAdapter()

    await make_tick(db, chat, Clock()).run_once({})

    [view] = chat.updates_for(server(card_id))
    assert view.card.id == card_id
    failed = [r for r in caplog.records if r.getMessage() == "stat_sample_failed"]
    assert len(failed) == 1
    assert failed[0].levelno == logging.WARNING
    assert getattr(failed[0], FIELDS_ATTR) == {"card_id": card_id}


async def test_no_log_record_carries_the_probe_host_the_title_or_a_player_name(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await make_card(db, "alpha", title=DISTINCTIVE_TITLE,
                    probe=cards.ProbeRef("dummy", DISTINCTIVE_HOST, 27015))

    def boom(conn: sqlite3.Connection, server_id: int, sample: Any) -> None:
        raise sqlite3.OperationalError(DISTINCTIVE_HOST)

    monkeypatch.setattr("lamppost.jobs.server_tick.write_sample", boom, raising=False)
    caplog.set_level(logging.DEBUG)

    await make_tick(db, FakeChatAdapter(), Clock(), probe=FailingProbe()).run_once({})

    assert caplog.records
    for record in caplog.records:
        text = record.getMessage() + repr(getattr(record, FIELDS_ATTR, {}))
        assert DISTINCTIVE_HOST not in text
        assert DISTINCTIVE_TITLE not in text
