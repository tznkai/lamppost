# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0011 against real SQLite files: a v10 database gains schema_versions at core 11 and keeps every row."""

from __future__ import annotations

import contextlib
import dataclasses
import sqlite3
from pathlib import Path

import pytest

import lamppost.store.db as dbmod
from lamppost.app import open_database
from lamppost.store.db import DatabaseRefused
from tests.migration_util import open_at
from tests.v10_fixture import V10Rows, seed_v10


def _versions(path: Path) -> dict[str, int]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return dict(c.execute("SELECT component, version FROM schema_versions").fetchall())


def _user_version(path: Path) -> int:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def _row_counts(path: Path) -> dict[str, int]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        tables = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        return {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def _all_text(path: Path) -> set[str]:
    values: set[str] = set()
    with contextlib.closing(sqlite3.connect(path)) as c:
        for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"):
            for row in c.execute(f'SELECT * FROM "{table}"'):
                values.update(v for v in row if isinstance(v, str))
    return values


def _bytes_and_mtime(path: Path) -> tuple[bytes, int]:
    return path.read_bytes(), path.stat().st_mtime_ns


# AC2.1 ------------------------------------------------------------------------------------------------

def test_v10_database_upgrades_to_core_11_with_backup_and_every_row_kept(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    rows: V10Rows = seed_v10(path, monkeypatch)
    counts_before = _row_counts(path)
    text_before = _all_text(path)

    open_at(path, monkeypatch, core=11).close()

    assert _versions(path)["core"] == 11
    assert _user_version(path) == 11
    assert path.with_name("panel.db.pre-v11").exists()
    counts_after = _row_counts(path)
    for table, count in counts_before.items():
        assert counts_after[table] == count, table
    text_after = _all_text(path)
    assert text_before <= text_after
    for field in dataclasses.fields(rows):
        if field.name.endswith("_message_id"):
            assert getattr(rows, field.name) in text_after, field.name


def test_fresh_database_ends_at_core_11_with_no_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"

    open_at(path, monkeypatch, core=11).close()

    assert _versions(path) == {"core": 11}
    assert _user_version(path) == 11
    assert list(tmp_path.glob("panel.db.pre-*")) == []


def test_v10_file_is_refused_by_a_v10_only_build_and_left_untouched(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    before = _bytes_and_mtime(path)
    real = dbmod.load_migrations
    monkeypatch.setattr(dbmod, "load_migrations", lambda: real()[:10])
    monkeypatch.setattr(dbmod, "LATEST_VERSION", 10)

    with pytest.raises(DatabaseRefused) as info:
        dbmod.Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert _bytes_and_mtime(path) == before


# AC2.2 ------------------------------------------------------------------------------------------------

def test_core_version_14_in_schema_versions_is_refused_and_untouched(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("UPDATE schema_versions SET version = 14 WHERE component = 'core'")
        c.commit()
    before = _bytes_and_mtime(path)

    with pytest.raises(DatabaseRefused) as info:
        dbmod.Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert _bytes_and_mtime(path) == before
    assert list(tmp_path.glob("panel.db.pre-*")) == []


def test_unknown_component_row_is_refused_and_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("INSERT INTO schema_versions (component, version) VALUES ('web', 1)")
        c.commit()
    before = _bytes_and_mtime(path)

    with pytest.raises(DatabaseRefused) as info:
        dbmod.Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert _bytes_and_mtime(path) == before


# AC2.3 ------------------------------------------------------------------------------------------------

def test_garbage_file_is_quarantined_through_open_database_and_no_database_is_created(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    path.write_bytes(b"not a database" * 100)

    with pytest.raises(DatabaseRefused) as info:
        open_database(path)

    assert info.value.reason == "quarantined"
    assert not path.exists()
    assert path.with_name("panel.db.corrupt").exists()
