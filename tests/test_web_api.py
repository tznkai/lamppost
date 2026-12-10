# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's JSON API, static routes and security headers, over a database the core seeds: the response shapes,
the 14-day cap, the 400 and 404 refusals, the headers on every response, and the request log."""

import logging
import sqlite3
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
import pytest

from lamppost.app import open_database
from lamppost.domain import cards
from lamppost.store.db import LATEST_VERSION
from lamppost.stats.sweep import sweep
from lamppost.stats.template import DEFAULT_HEATMAP_BLOCKS, parse_template
from lamppost_web.app import make_app
from lamppost_web.config import WebConfig
from lamppost_web.store import open_read_only
from tests.web_util import production_logging, records, serving

DAY = 86400
UTC = ZoneInfo("UTC")
T0 = 1_800_000_000 - (1_800_000_000 % DAY)   # a UTC midnight
NOW = T0 + 30 * DAY
SAMPLE_START = NOW - 16 * DAY
PROBE_IP = ".".join(["203", "0", "113", "77"])   # built from parts, as tests/test_history_scan.py does
ADDRESS = "play.example.invalid"
PORT = "27015"
CSP = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'"
ROUTES = ("/api/servers", "/api/config")


def make_config(path: Path) -> WebConfig:
    return WebConfig(
        db_path=path, session_time_zone=UTC, stats_heatmap_blocks=parse_template(DEFAULT_HEATMAP_BLOCKS),
        poll_interval_seconds=60, bind="127.0.0.1", port=8086, log_level="INFO",
    )


async def seed(path: Path) -> dict[str, int]:
    """Two probed cards with five-minute samples for sixteen days, and a third with one day of samples. Each card's
    probe host and port are the ones the responses must never carry, except the third's, which is the sparse grid."""
    db = open_database(path)
    ids: dict[str, int] = {}

    def create(conn: Any) -> None:
        for slug, title, probe in (
            ("alpha", "Distinctive Alpha Title", cards.ProbeRef("minecraft", PROBE_IP, 25565)),
            ("beta", "Beta Venue", cards.ProbeRef("a2s", ADDRESS, int(PORT))),
            ("gamma", "Gamma Sparse", cards.ProbeRef("a2s", ADDRESS, int(PORT))),
        ):
            card_id = cards.create_card(conn, slug=slug, title=title, author_id="1000", now=T0)
            cards.set_state(conn, card_id, "live", T0)
            cards.set_probe(conn, card_id, probe)
            ids[slug] = card_id

    await db.run(create)
    rows: list[tuple[int, int, str, int, int]] = []
    for ts in range(SAMPLE_START, NOW - 60, 300):
        rows.append((ids["alpha"], ts, "up", 3 + (ts // 300) % 5, 20))
        rows.append((ids["beta"], ts, "up", 1 + (ts // 300) % 4, 16))
    for ts in range(SAMPLE_START, SAMPLE_START + DAY, 300):
        rows.append((ids["gamma"], ts, "up", 2, 10))
    await db.run(lambda c: c.executemany(
        "INSERT INTO stat_sample (server_id, ts, state, online, max) VALUES (?, ?, ?, ?, ?)", rows))
    await db.run(lambda c: sweep(c, now=NOW, carry=180, tz=UTC))
    db.close()
    return ids


@pytest.fixture
async def seeded(tmp_path: Path) -> tuple[Path, dict[str, int]]:
    path = tmp_path / "panel.db"
    ids = await seed(path)
    return path, ids


async def client_for(aiohttp_client: Any, path: Path) -> Any:
    app = make_app(make_config(path), conn_factory=lambda: open_read_only(path), clock=lambda: NOW)
    return await aiohttp_client(app)


async def test_servers_has_exactly_the_three_keys_and_no_host(aiohttp_client: Any, seeded) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    response = await client.get("/api/servers")
    assert response.status == 200
    body = await response.json()
    assert [b["id"] for b in body] == [ids["alpha"], ids["beta"], ids["gamma"]]
    for entry in body:
        assert set(entry) == {"id", "title", "kind"}
        assert isinstance(entry["id"], int) and isinstance(entry["title"], str) and isinstance(entry["kind"], str)
    assert [b["kind"] for b in body] == ["minecraft", "a2s", "a2s"]


async def test_buckets_have_the_design_keys_and_are_capped_at_fourteen_days(aiohttp_client: Any, seeded) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    response = await client.get(f"/api/buckets?server={ids['alpha']}&from={NOW - 20 * DAY}&to={NOW}")
    assert response.status == 200
    body = await response.json()
    assert body, "the seeded server has buckets"
    for bucket in body:
        assert set(bucket) == {"start", "min", "max", "mean", "median", "observed_s", "capacity"}
        assert bucket["start"] >= NOW - 14 * DAY
    assert sorted(b["start"] for b in body) == [b["start"] for b in body]


async def test_grid_has_seven_rows_of_96_cells_and_empty_cells_are_zero(aiohttp_client: Any, seeded) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    body = await (await client.get(f"/api/grid?server={ids['gamma']}")).json()
    assert set(body) == {"zone", "slots"}
    assert body["zone"] == "UTC"
    assert len(body["slots"]) == 7
    cells = [cell for row in body["slots"] for cell in row]
    assert all(len(row) == 96 for row in body["slots"])
    assert all(set(cell) == {"sum", "n"} for cell in cells)
    assert {"sum": 0, "n": 0} in cells          # the sparse card has days with no fold
    assert any(cell["n"] > 0 for cell in cells)


async def test_config_has_the_canonical_template_the_zone_and_the_poll_interval(aiohttp_client: Any, seeded) -> None:
    path, _ = seeded
    client = await client_for(aiohttp_client, path)
    body = await (await client.get("/api/config")).json()
    assert body == {"blocks": "02:00,08:00,15:00-24:00/15m", "zone": "UTC", "poll_interval_s": 60}


async def test_no_response_holds_a_host_an_address_a_port_or_a_host_key(aiohttp_client: Any, seeded) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    paths = [
        "/api/servers", "/api/config",
        *(f"/api/buckets?server={ids[s]}" for s in ("alpha", "beta", "gamma")),
        *(f"/api/grid?server={ids[s]}" for s in ("alpha", "beta", "gamma")),
    ]
    text = "".join([await (await client.get(p)).text() for p in paths])
    for forbidden in (PROBE_IP, ADDRESS, PORT, '"host"', '"address"', '"port"'):
        assert forbidden not in text


@pytest.mark.parametrize(("query", "name"), [
    ("/api/buckets?server=abc", "server"),
    ("/api/buckets?server=", "server"),
    ("/api/buckets", "server"),
    ("/api/buckets?server=1&server=2", "server"),
    ("/api/grid?server=1234567890123", "server"),
    ("/api/buckets?server=1&from=-1", "from"),
    ("/api/buckets?server=1&from=5&to=5", "from"),
    ("/api/buckets?server=1&to=abc", "to"),
    ("/api/buckets?server=1&foo=1", "foo"),
    ("/api/grid?server=1&foo=1", "foo"),
    ("/api/servers?foo=1", "foo"),
    ("/api/config?server=1", "server"),
])
async def test_bad_parameters_return_400_with_the_parameter_named(aiohttp_client: Any, seeded, query, name) -> None:
    path, _ = seeded
    client = await client_for(aiohttp_client, path)
    response = await client.get(query)
    assert response.status == 400
    assert await response.json() == {"error": "bad_parameter", "name": name}


@pytest.mark.parametrize("route", ["/api/buckets?server=999", "/api/grid?server=999"])
async def test_an_unknown_server_is_404(aiohttp_client: Any, seeded, route) -> None:
    path, _ = seeded
    client = await client_for(aiohttp_client, path)
    response = await client.get(route)
    assert response.status == 404
    assert await response.json() == {"error": "unknown_server"}


async def test_every_response_carries_the_csp_and_the_two_extra_headers(aiohttp_client: Any, seeded) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    for route in ("/", "/static/app.mjs", "/api/servers", "/no-such-page", f"/api/grid?server={ids['alpha']}"):
        response = await client.get(route)
        assert response.headers["Content-Security-Policy"] == CSP, route
        assert response.headers["X-Content-Type-Options"] == "nosniff", route
        assert response.headers["Referrer-Policy"] == "no-referrer", route


async def test_the_index_page_is_served_and_module_scripts_are_text_javascript(aiohttp_client: Any, seeded) -> None:
    path, _ = seeded
    client = await client_for(aiohttp_client, path)
    assert (await client.get("/")).status == 200
    module = await client.get("/static/app.mjs")
    assert module.status == 200
    assert module.headers["Content-Type"].startswith("text/javascript")


async def test_request_logs_carry_only_the_status_and_the_duration(aiohttp_client: Any, seeded, caplog) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    caplog.set_level(logging.INFO)
    await client.get(f"/api/buckets?server={ids['alpha']}")
    await client.get("/api/buckets?server=999")
    await client.get("/no-such-page")
    records = [r for r in caplog.records if r.getMessage() == "web_request"]
    assert len(records) == 3
    for record in records:
        fields = record.panel_fields
        assert set(fields) == {"status", "duration_ms"}
        assert isinstance(fields["status"], int)
    assert [r.panel_fields["status"] for r in records] == [200, 404, 404]


async def test_the_request_paths_and_queries_are_never_logged(aiohttp_client: Any, seeded, caplog) -> None:
    path, ids = seeded
    client = await client_for(aiohttp_client, path)
    caplog.set_level(logging.INFO)
    await client.get(f"/api/grid?server={ids['alpha']}")
    # The applet's own records only: the aiohttp access log is disabled in production (run_app(access_log=None)), but
    # the test client enables it, and that line is aiohttp's, not the applet's.
    applet = [r for r in caplog.records if r.name.startswith("lamppost_web")]
    text = " ".join(f"{r.getMessage()} {getattr(r, 'panel_fields', {})}" for r in applet)
    assert applet and "/api/grid" not in text


def _broken(error: Exception):
    def factory():
        raise error
    return factory


async def test_a_database_error_is_a_503_with_one_fixed_record_and_no_address_or_message(tmp_path: Path) -> None:
    app = make_app(make_config(tmp_path / "panel.db"),
                   conn_factory=_broken(sqlite3.OperationalError("unable to open database file")), clock=lambda: NOW)
    with production_logging() as buffer:
        async with serving(app) as base, aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/servers") as response:
                assert response.status == 503
                assert await response.json() == {"error": "database_unavailable"}
                assert response.headers["Content-Security-Policy"] == CSP
    text = buffer.getvalue()
    assert "127.0.0.1" not in text
    assert "from" not in text
    assert "unable to open" not in text
    errors = [r for r in records(buffer) if r["event"] == "web_database_error"]
    assert len(errors) == 1
    assert errors[0]["reason"] == "OperationalError"
    assert errors[0]["level"] == "ERROR"


async def test_an_unexpected_error_is_a_500_with_the_request_failed_record_and_no_message(tmp_path: Path) -> None:
    app = make_app(make_config(tmp_path / "panel.db"),
                   conn_factory=_broken(RuntimeError("SENTINEL-internal-detail")), clock=lambda: NOW)
    with production_logging() as buffer:
        async with serving(app) as base, aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/grid?server=1") as response:
                assert response.status == 500
                assert await response.json() == {"error": "request_failed"}
                assert response.headers["Content-Security-Policy"] == CSP
    text = buffer.getvalue()
    assert "SENTINEL" not in text
    assert "127.0.0.1" not in text
    failed = [r for r in records(buffer) if r["event"] == "web_request_failed"]
    assert [r["reason"] for r in failed] == ["RuntimeError"]
    statuses = [r["status"] for r in records(buffer) if r["event"] == "web_request"]
    assert statuses == [500]


async def test_a_schema_bump_after_start_is_refused_on_the_next_request(seeded) -> None:
    path, _ = seeded
    app = make_app(make_config(path), conn_factory=lambda: open_read_only(path), clock=lambda: NOW)
    with production_logging() as buffer:
        async with serving(app) as base, aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/servers") as before:
                assert before.status == 200
            writer = sqlite3.connect(path)
            try:
                with writer:
                    writer.execute("UPDATE schema_versions SET version = ? WHERE component = 'core'",
                                   (LATEST_VERSION + 1,))
            finally:
                writer.close()
            async with session.get(f"{base}/api/servers") as after:
                assert after.status == 503
                assert await after.json() == {"error": "schema_mismatch"}
                assert after.headers["Content-Security-Policy"] == CSP
    mismatches = [r for r in records(buffer) if r["event"] == "web_schema_mismatch"]
    assert len(mismatches) == 1
    assert mismatches[0]["code"] == LATEST_VERSION + 1
