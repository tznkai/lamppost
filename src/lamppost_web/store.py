# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's database access: a read-only connection, and the core schema check that refuses a mismatch."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from lamppost.store.db import LATEST_VERSION


class SchemaMismatch(Exception):
    def __init__(self, found: int) -> None:
        super().__init__(found)
        self.found = found


def open_read_only(path: Path) -> sqlite3.Connection:
    """Open an existing database read-only. A missing file is an error, and nothing is created."""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    return conn


def _core_version(conn: sqlite3.Connection) -> int:
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_versions'").fetchone()
    if has_table is None:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    row = conn.execute("SELECT version FROM schema_versions WHERE component = 'core'").fetchone()
    return 0 if row is None else int(row[0])


def check_schema(conn: sqlite3.Connection) -> None:
    """Raise SchemaMismatch unless the core version in the database is the one this install was built for."""
    found = _core_version(conn)
    if found != LATEST_VERSION:
        raise SchemaMismatch(found)
