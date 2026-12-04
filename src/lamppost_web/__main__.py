# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`python -m lamppost_web`: the read-only web applet. Exit 2 for a configuration error or a command-line argument, 3 when
the database is missing, is not a database, or is on another core schema, and 1 when the address cannot be bound. The
database file is never written."""

from __future__ import annotations

import logging
import sqlite3
import sys
from collections.abc import Sequence
from functools import partial

from aiohttp import web

from lamppost.logs import log_event
from lamppost_web.app import make_app
from lamppost_web.config import WebConfig, WebConfigError
from lamppost_web.logs import configure_logging
from lamppost_web.store import SchemaMismatch, check_schema, open_read_only

log = logging.getLogger(__name__)
USAGE = "usage: python -m lamppost_web"


def main(argv: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if args:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        config = WebConfig.from_env()
    except WebConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    configure_logging(config.log_level)
    if not config.db_path.is_file():
        log_event(log, "web_database_missing", level=logging.ERROR)
        return 3
    try:
        conn = open_read_only(config.db_path)
        try:
            check_schema(conn)
        finally:
            conn.close()
    except SchemaMismatch as exc:
        log_event(log, "web_schema_mismatch", level=logging.ERROR, code=exc.found)
        return 3
    except sqlite3.Error:
        log_event(log, "web_database_unavailable", level=logging.ERROR)
        return 3
    app = make_app(config, conn_factory=partial(open_read_only, config.db_path))
    try:
        web.run_app(app, host=config.bind, port=config.port, print=None, access_log=None)
    except OSError:     # the address is in use or not ours to bind; the error text carries the address, so it is not logged
        log_event(log, "web_bind_failed", level=logging.ERROR)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
