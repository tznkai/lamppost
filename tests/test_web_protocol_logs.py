# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A malformed HTTP request, sent as raw bytes over a socket to the web applet under the production logging setup.
aiohttp logs such requests through its own loggers with the peer address and the request bytes attached. The web
process rewrites those records to one fixed event, so neither the address nor a byte the client sent reaches the log."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from lamppost.stats.template import DEFAULT_HEATMAP_BLOCKS, parse_template
from lamppost_web.app import make_app
from lamppost_web.config import WebConfig
from tests.web_util import production_logging, records, serving

# A bad method (aiohttp logs it at DEBUG), a bad header (ERROR), and bytes that are not HTTP at all.
RAW_REQUESTS = (
    b"G@T /api/servers?secret=SENTINEL-query HTTP/1.1\r\nHost: example\r\n\r\n",
    b"GET /api/servers HTTP/1.1\r\nX-SENTINEL-Header: a\x01b\r\nBad Header Line SENTINEL-bytes\r\n\r\n",
    b"\x16\x03\x01SENTINEL-tls-bytes\r\n\r\n",
)
READ_TIMEOUT = 10


def _config(path: Path) -> WebConfig:
    return WebConfig(
        db_path=path, session_time_zone=ZoneInfo("UTC"),
        stats_heatmap_blocks=parse_template(DEFAULT_HEATMAP_BLOCKS), poll_interval_seconds=60,
        bind="127.0.0.1", port=8086, log_level="INFO",
    )


def _no_database() -> sqlite3.Connection:
    raise AssertionError("a malformed request never reaches a handler")


async def _send_raw(port: int, payload: bytes) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(payload)
        await writer.drain()
        await asyncio.wait_for(reader.read(), timeout=READ_TIMEOUT)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
async def test_a_malformed_request_leaves_no_address_or_request_bytes_in_the_log(tmp_path: Path, level: str) -> None:
    app = make_app(_config(tmp_path / "panel.db"), conn_factory=_no_database, clock=lambda: 0)
    with production_logging(level) as buffer:
        async with serving(app) as base:
            port = int(base.rsplit(":", 1)[1])
            for payload in RAW_REQUESTS:
                await _send_raw(port, payload)
    text = buffer.getvalue()
    for forbidden in ("127.0.0.1", "SENTINEL", "secret", "Bad Header", "example"):
        assert forbidden not in text, forbidden
    protocol = [r for r in records(buffer) if r["event"] == "web_protocol_error"]
    assert protocol, "the bad header is logged by aiohttp at ERROR, and the record survives as the fixed event"
    assert any(r["level"] == "ERROR" for r in protocol)
