# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's read-only store: a write fails, the file is untouched, and a schema mismatch is refused."""

import sqlite3
from pathlib import Path

import pytest

from lamppost.app import open_database
from lamppost.store.db import LATEST_VERSION
from lamppost_web.store import SchemaMismatch, check_schema, open_read_only


def _make_db(path: Path) -> None:
    open_database(path).close()


def _set_core_version(path: Path, version: int) -> None:
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute("UPDATE schema_versions SET version = ? WHERE component = 'core'", (version,))
    finally:
        conn.close()


def test_a_write_through_the_read_only_connection_fails_and_leaves_the_file_unchanged(tmp_path):
    path = tmp_path / "panel.db"
    _make_db(path)
    before = path.read_bytes()
    conn = open_read_only(path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO schema_versions (component, version) VALUES ('probe', 1)")
    finally:
        conn.close()
    assert path.read_bytes() == before


def test_the_connection_is_query_only_and_reads_the_schema(tmp_path):
    path = tmp_path / "panel.db"
    _make_db(path)
    conn = open_read_only(path)
    try:
        assert conn.execute("PRAGMA query_only").fetchone() == (1,)
        check_schema(conn)
    finally:
        conn.close()


def test_a_missing_file_is_refused_and_no_file_is_created(tmp_path):
    path = tmp_path / "absent.db"
    with pytest.raises(sqlite3.OperationalError):
        open_read_only(path)
    assert not path.exists()


@pytest.mark.parametrize("delta", [-1, 1])
def test_a_core_version_one_off_either_way_is_a_schema_mismatch(tmp_path, delta):
    path = tmp_path / "panel.db"
    _make_db(path)
    _set_core_version(path, LATEST_VERSION + delta)
    before = path.read_bytes()
    conn = open_read_only(path)
    try:
        with pytest.raises(SchemaMismatch) as info:
            check_schema(conn)
    finally:
        conn.close()
    assert info.value.found == LATEST_VERSION + delta
    assert path.read_bytes() == before
