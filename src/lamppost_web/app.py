# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's aiohttp application. This is a placeholder: the routes and the CSP header come in the next change."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

from aiohttp import web

from lamppost_web.config import WebConfig

ConnFactory = Callable[[], sqlite3.Connection]


def make_app(config: WebConfig, *, conn_factory: ConnFactory, clock: Callable[[], float] = time.time) -> web.Application:
    return web.Application()
