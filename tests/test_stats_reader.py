# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stats reader (stats Task 7): plain SQL over the stats tables, synchronous so the web applet can use it."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from lamppost.domain import cards
from lamppost.stats.reader import SqliteStatsReader
from lamppost.stats.template import parse_template
from lamppost.stats.timeline import BucketStats
from lamppost.store.db import Database

TZ = ZoneInfo("UTC")
BLOCKS = parse_template("02:00,08:00,15:00-24:00/15m")
DAY = 86400
T0 = 1_800_000_000 - (1_800_000_000 % DAY)   # a UTC midnight
NOW = T0 + 20 * DAY


async def read(db: Database, fn: Any) -> Any:
    """Runs a reader call on the database's connection, as the applet's read-only connection would."""
    return await db.run(lambda c: fn(SqliteStatsReader(c, tz=TZ, blocks=BLOCKS, now=NOW)))


async def make_server(db: Database, slug: str, *, state: str = "live", probe_kind: str | None = None) -> int:
    def create(conn: Any) -> int:
        card_id = cards.create_card(conn, slug=slug, title=slug.title(), author_id="1000", now=T0)
        cards.set_state(conn, card_id, state, T0)
        if probe_kind is not None:
            cards.set_probe(conn, card_id, cards.ProbeRef(probe_kind, "alpha-host", 25565))
        return card_id

    return await db.run(create)


async def test_servers_list_probed_and_stats_bearing_servers_and_never_a_host(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    probed = await make_server(db, "probed", probe_kind="minecraft")
    archived = await make_server(db, "retired", state="archived", probe_kind="a2s")
    no_probe = await make_server(db, "stats-only", probe_kind=None)
    await db.run(lambda c: c.execute("INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, 0, 0, 1, 1)",
                                     (no_probe,)))
    await make_server(db, "bare-draft", state="draft")

    servers = await read(db, lambda r: r.servers())

    assert [(s.id, s.title, s.kind) for s in servers] == [
        (probed, "Probed", "minecraft"),
        (archived, "Retired", "a2s"),
        (no_probe, "Stats-Only", ""),
    ]
    assert "alpha-host" not in repr(servers)


async def test_buckets_clamp_to_the_last_fourteen_days(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "steady", probe_kind="minecraft")

    def add(conn: Any) -> None:
        conn.executemany(
            "INSERT INTO stat_bucket (server_id, start_ts, min, max, mean, median, observed_s, capacity) "
            "VALUES (?, ?, 1, 2, 1.5, 1.0, 900, NULL)",
            [(server, T0 + day * DAY) for day in range(20)])

    await db.run(add)
    window_start = NOW - 20 * DAY    # a 20-day span asked for: only the last 14 days may come back

    buckets = await read(db, lambda r: r.buckets(server, window_start, NOW))

    assert [b.start_ts for b in buckets] == [T0 + day * DAY for day in range(6, 20)]
    assert all(isinstance(b, BucketStats) for b in buckets)


async def test_grid_has_seven_rows_of_ninety_six_slots(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "gridded", probe_kind="minecraft")
    await db.run(lambda c: c.execute(
        "INSERT INTO stat_grid (server_id, weekday, slot, sum, n) VALUES (?, 2, 40, 9.0, 3)", (server,)))

    grid = await read(db, lambda r: r.grid(server))

    assert len(grid) == 7 and all(len(row) == 96 for row in grid)
    assert grid[2][40] is not None and (grid[2][40].sum, grid[2][40].n) == (9.0, 3)
    assert grid[0][0] is None


async def test_report_uses_the_configured_blocks_and_flags_missing_data(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    server = await make_server(db, "reported", probe_kind="minecraft")

    report = await read(db, lambda r: r.report(server))

    assert report.blocks == BLOCKS
    assert len(report.cells) == 7 and all(len(row) == len(BLOCKS) for row in report.cells)
    assert report.insufficient_data is True
    assert report.busiest is None
    local_day = datetime.fromtimestamp(NOW, TZ).date()
    assert report.week_start == (local_day - timedelta(days=local_day.weekday())).isoformat()


async def test_a_report_for_a_server_that_does_not_exist_raises_lookup_error(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    await make_server(db, "alpha")

    with pytest.raises(LookupError):
        await read(db, lambda reader: reader.report(999))
