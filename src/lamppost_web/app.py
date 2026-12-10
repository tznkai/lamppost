# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's aiohttp application: four JSON routes over the core's stats reader, the static files, and one CSP
header on every response. Each request opens and closes its own read-only connection. Building the app binds nothing."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from aiohttp import web

from lamppost.logs import log_event
from lamppost.stats.reader import WINDOW_SECONDS, SqliteStatsReader
from lamppost.stats.template import format_template
from lamppost.stats.timeline import BucketStats
from lamppost_web.config import WebConfig
from lamppost_web.store import SchemaMismatch, check_schema

log = logging.getLogger(__name__)
CSP = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'"
STATIC_DIR = Path(__file__).resolve().parent / "static"
DIGITS = re.compile(r"[0-9]{1,12}")
ALLOWED_PARAMS: Mapping[str, frozenset[str]] = {
    "servers": frozenset(),
    "buckets": frozenset({"server", "from", "to"}),
    "grid": frozenset({"server"}),
    "config": frozenset(),
}
ConnFactory = Callable[[], sqlite3.Connection]
Clock = Callable[[], float]


class _BadParameter(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class _UnknownServer(Exception):
    pass


def _guarded(handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
    @functools.wraps(handler)
    async def wrapped(request: web.Request) -> web.StreamResponse:
        try:
            return await handler(request)
        except _BadParameter as exc:
            return web.json_response({"error": "bad_parameter", "name": exc.name}, status=400)
        except _UnknownServer:
            return web.json_response({"error": "unknown_server"}, status=404)
    return wrapped


def _check_names(request: web.Request, allowed: frozenset[str]) -> None:
    for name in request.query.keys():
        if name not in allowed:
            raise _BadParameter(name)


def _single(request: web.Request, name: str) -> str | None:
    values = request.query.getall(name, [])
    if len(values) > 1:
        raise _BadParameter(name)
    return values[0] if values else None


def _number(request: web.Request, name: str) -> int | None:
    raw = _single(request, name)
    if raw is None:
        return None
    if DIGITS.fullmatch(raw) is None:
        raise _BadParameter(name)
    return int(raw)


def _server_param(request: web.Request) -> int:
    server = _number(request, "server")
    if server is None:
        raise _BadParameter("server")
    return server


def _bucket_json(bucket: BucketStats) -> dict[str, Any]:
    return {"start": bucket.start_ts, "min": bucket.min, "max": bucket.max, "mean": bucket.mean,
            "median": bucket.median, "observed_s": bucket.observed_s, "capacity": bucket.capacity}


@web.middleware
async def _map_errors(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
    """Covers every route, so aiohttp never sees an unhandled exception (its log of one carries the traceback). A
    database error or a schema mismatch is a 503, any other error a 500. Each logs one fixed event with the exception's
    type name as its reason, never its message."""
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except SchemaMismatch as exc:
        log_event(log, "web_schema_mismatch", level=logging.ERROR, code=exc.found)
        return web.json_response({"error": "schema_mismatch"}, status=503)
    except sqlite3.Error as exc:
        log_event(log, "web_database_error", level=logging.ERROR, reason=type(exc).__name__)
        return web.json_response({"error": "database_unavailable"}, status=503)
    except Exception as exc:  # noqa: BLE001 - the last line of defence for every route
        log_event(log, "web_request_failed", level=logging.ERROR, reason=type(exc).__name__)
        return web.json_response({"error": "request_failed"}, status=500)


@web.middleware
async def _log_request(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]):
    started = time.perf_counter()
    status = 500
    try:
        response = await handler(request)
        status = response.status
        return response
    except web.HTTPException as exc:
        status = exc.status
        raise
    finally:
        log_event(log, "web_request", status=status, duration_ms=int((time.perf_counter() - started) * 1000))


async def _security_headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"


def make_app(config: WebConfig, *, conn_factory: ConnFactory, clock: Clock = time.time) -> web.Application:
    # Module scripts are served as text/javascript: aiohttp's FileResponse has its own MIME table, and it maps .mjs
    # because CPython 3.12 and later know that type. test_the_index_page_is_served_and_module_scripts_are_text_javascript
    # guards it. The request log (_log_request) is outermost, so it records the status the client got.
    app = web.Application(middlewares=[_log_request, _map_errors])
    app.on_response_prepare.append(_security_headers)

    async def read(fn: Callable[[SqliteStatsReader], Any]) -> Any:
        now = int(clock())

        def run() -> Any:
            conn = conn_factory()
            try:
                check_schema(conn)      # every request, not only at startup: a bot upgrade can migrate under us
                return fn(SqliteStatsReader(conn, tz=config.session_time_zone, blocks=config.stats_heatmap_blocks,
                                            now=now))
            finally:
                conn.close()

        return await asyncio.to_thread(run)

    async def index(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    @_guarded
    async def servers(request: web.Request) -> web.Response:
        _check_names(request, ALLOWED_PARAMS["servers"])
        rows = await read(lambda reader: reader.servers())
        return web.json_response([{"id": s.id, "title": s.title, "kind": s.kind} for s in rows])

    @_guarded
    async def buckets(request: web.Request) -> web.Response:
        _check_names(request, ALLOWED_PARAMS["buckets"])
        server = _server_param(request)
        now = int(clock())
        until = _number(request, "to")
        until = now if until is None else until
        since = _number(request, "from")
        since = until - WINDOW_SECONDS if since is None else since
        if since >= until:
            raise _BadParameter("from")
        since = max(since, until - WINDOW_SECONDS)

        def fetch(reader: SqliteStatsReader) -> list[dict[str, Any]]:
            if not any(s.id == server for s in reader.servers()):
                raise _UnknownServer()
            return [_bucket_json(b) for b in reader.buckets(server, since, until)]

        return web.json_response(await read(fetch))

    @_guarded
    async def grid(request: web.Request) -> web.Response:
        _check_names(request, ALLOWED_PARAMS["grid"])
        server = _server_param(request)

        def fetch(reader: SqliteStatsReader) -> dict[str, Any]:
            if not any(s.id == server for s in reader.servers()):
                raise _UnknownServer()
            rows = reader.grid(server)
            slots = [[{"sum": cell.sum, "n": cell.n} if cell is not None else {"sum": 0, "n": 0} for cell in row]
                     for row in rows]
            return {"zone": config.session_time_zone.key, "slots": slots}

        return web.json_response(await read(fetch))

    @_guarded
    async def settings(request: web.Request) -> web.Response:
        _check_names(request, ALLOWED_PARAMS["config"])
        return web.json_response({
            "blocks": format_template(config.stats_heatmap_blocks),
            "zone": config.session_time_zone.key,
            "poll_interval_s": config.poll_interval_seconds,
        })

    app.router.add_get("/", index)
    app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
    app.router.add_get("/api/servers", servers)
    app.router.add_get("/api/buckets", buckets)
    app.router.add_get("/api/grid", grid)
    app.router.add_get("/api/config", settings)
    return app
