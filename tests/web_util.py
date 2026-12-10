# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Helpers for the web applet's tests that need the production shape: a runner with the access log off and loopback
only, and the production logging setup (configure_logging), with its output captured in a buffer."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

from aiohttp import web

from lamppost_web.logs import configure_logging


@asynccontextmanager
async def serving(app: web.Application) -> AsyncIterator[str]:
    """Serve the app on 127.0.0.1 with an ephemeral port, as run_app(access_log=None) does, and yield the base URL."""
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        _, port = runner.addresses[0][:2]
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


@contextmanager
def production_logging(level: str = "INFO") -> Iterator[io.StringIO]:
    """The web process's logging setup, writing JSON lines to a buffer. The root logger is restored afterwards."""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    buffer = io.StringIO()
    handler = configure_logging(level, stream=buffer)
    try:
        yield buffer
    finally:
        root.removeHandler(handler)
        for old in saved_handlers:
            if old not in root.handlers:
                root.addHandler(old)
        root.setLevel(saved_level)
        logging.captureWarnings(False)


def records(buffer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
