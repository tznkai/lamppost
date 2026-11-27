# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""open_at pins registered migration sets through its `extra` argument, and the runner refuses an extra set without
schema_versions."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

import lamppost.app
import lamppost.store.db as dbmod
from lamppost.store.db import MigrationSet
from tests.migration_util import open_at

TESTCOMP = MigrationSet("testcomp", "tests_migration_pkg_a")
OTHERCOMP = MigrationSet("othercomp", "tests_migration_pkg_b")
TESTCOMP_SQL = ["CREATE TABLE t_a (a INTEGER) STRICT;", "CREATE TABLE t_b (b INTEGER) STRICT;"]
OTHERCOMP_SQL = ["CREATE TABLE o_a (a INTEGER) STRICT;"]


@pytest.fixture
def two_sets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register two temporary sets, with their migrations supplied here; the core is read as usual."""
    monkeypatch.setattr(lamppost.app, "MIGRATION_SETS", (TESTCOMP, OTHERCOMP))
    real = dbmod.load_migrations

    def fake(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
        if package == "tests_migration_pkg_a":
            return list(enumerate(TESTCOMP_SQL, start=1))
        if package == "tests_migration_pkg_b":
            return list(enumerate(OTHERCOMP_SQL, start=1))
        return real(package, folder)

    monkeypatch.setattr(dbmod, "load_migrations", fake)


def _versions(path: Path) -> dict[str, int]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return dict(c.execute("SELECT component, version FROM schema_versions").fetchall())


def _tables(path: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_extra_pins_the_named_set_to_its_count_and_leaves_out_the_rest(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch,
                                                                      two_sets: None) -> None:
    path = tmp_path / "panel.db"

    open_at(path, monkeypatch, core=11, extra={"testcomp": 1}).close()

    assert _versions(path) == {"core": 11, "testcomp": 1}
    tables = _tables(path)
    assert "t_a" in tables
    assert "t_b" not in tables     # pinned to its first migration
    assert "o_a" not in tables     # registered, not named in extra: left out


def test_extra_pins_every_named_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_sets: None) -> None:
    path = tmp_path / "panel.db"

    open_at(path, monkeypatch, core=11, extra={"testcomp": 2, "othercomp": 1}).close()

    assert _versions(path) == {"core": 11, "testcomp": 2, "othercomp": 1}
    assert {"t_a", "t_b", "o_a"} <= _tables(path)


def test_registered_set_not_named_in_extra_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       two_sets: None) -> None:
    path = tmp_path / "panel.db"

    open_at(path, monkeypatch, core=11).close()

    assert _versions(path) == {"core": 11}
    assert not {"t_a", "o_a"} & _tables(path)


@pytest.mark.parametrize("key", ["nope", "core"])
def test_unknown_extra_key_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_sets: None,
                                       key: str) -> None:
    with pytest.raises(ValueError):
        open_at(tmp_path / "panel.db", monkeypatch, core=11, extra={key: 1})


def test_extra_set_without_core_schema_versions_is_a_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    real = dbmod.load_migrations

    def core_only_to_10(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
        found = real(package, folder)
        return found[:10] if package == "lamppost.store" else found

    monkeypatch.setattr(dbmod, "load_migrations", core_only_to_10)

    with pytest.raises(RuntimeError):
        dbmod._migration_plan({"core": 10}, (TESTCOMP,))
