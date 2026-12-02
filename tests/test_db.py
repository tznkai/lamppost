# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Integration tests for lamppost.store.db against real SQLite files under tmp_path."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.resources
import logging
import os
import re
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

import lamppost.app
import lamppost.store.db as dbmod
from lamppost.logs import FIELDS_ATTR
from lamppost.store.db import Database, DatabaseRefused, MigrationSet
from tests.migration_util import open_at

EXPECTED_TABLES = {
    "cards", "card_location", "card_seats", "card_voice", "card_text_channel", "card_address", "card_manager",
    "card_probe",
    "card_runtime", "families", "family_members", "sessions", "rsvps", "requests",
}


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database.open(tmp_path / "d" / "panel.db", ())
    try:
        yield database
    finally:
        database.close()


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


# Packaging ------------------------------------------------------------------------------------------

def test_migration_is_a_package_resource() -> None:
    folder = importlib.resources.files("lamppost.store") / "migrations"
    assert "0001_init.sql" in {entry.name for entry in folder.iterdir()}
    assert "CREATE TABLE cards" in (folder / "0001_init.sql").read_text("utf-8")
    assert [version for version, _ in dbmod.load_migrations()] == list(range(1, len(dbmod.load_migrations()) + 1))
    # Named by package, the core set loads the same files and reaches at least 0011 (schema_versions); never the latest.
    by_package = [version for version, _ in dbmod.load_migrations("lamppost.store")]
    assert by_package == [version for version, _ in dbmod.load_migrations()]
    assert by_package[:11] == list(range(1, 12))


def test_migrations_leave_transactions_and_version_to_the_runner() -> None:
    for version, sql in dbmod.load_migrations():
        assert not re.search(r"\b(BEGIN|COMMIT|ROLLBACK)\b|user_version", sql, re.IGNORECASE), version


# AC4.1 ----------------------------------------------------------------------------------------------

async def test_missing_db_is_created_at_latest_version_with_all_tables(db: Database, tmp_path: Path) -> None:
    assert (tmp_path / "d" / "panel.db").exists()
    version = await db.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0])
    assert version == dbmod.LATEST_VERSION
    names = await db.run(lambda c: _tables(c))
    assert EXPECTED_TABLES <= names


async def test_new_db_has_pragmas_on(db: Database) -> None:
    assert await db.run(lambda c: c.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
    assert await db.run(lambda c: c.execute("PRAGMA secure_delete").fetchone()[0]) == 1
    assert await db.run(lambda c: c.execute("PRAGMA journal_mode").fetchone()[0]) == "wal"


async def test_new_db_writes_no_backup(db: Database, tmp_path: Path) -> None:
    assert list((tmp_path / "d").glob("*.pre-v*")) == []


# AC4.2 ----------------------------------------------------------------------------------------------

def _make_legacy_v0(path: Path) -> None:
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("CREATE TABLE legacy(x)")
        c.execute("INSERT INTO legacy(x) VALUES ('kept-row')")
        c.commit()


async def test_older_db_is_backed_up_and_migrated_with_data_kept(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    _make_legacy_v0(path)

    database = Database.open(path, ())
    try:
        backup = path.with_name(path.name + ".pre-v1")
        assert backup.exists()
        with contextlib.closing(sqlite3.connect(backup)) as b:
            assert b.execute("SELECT x FROM legacy").fetchall() == [("kept-row",)]
        assert await database.run(lambda c: c.execute("SELECT x FROM legacy").fetchall()) == [("kept-row",)]
        version = await database.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0])
        assert version == dbmod.LATEST_VERSION
    finally:
        database.close()


async def test_second_migration_backs_up_to_pre_next_and_keeps_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    first = Database.open(path, ())
    try:
        await first.run(lambda c: c.execute("INSERT INTO families (id, created_at) VALUES (7, 1)"))
    finally:
        first.close()

    real = dbmod.load_migrations()
    n = len(real)
    # STRICT needs a datatype on every column, so the plan's literal "extra(x)" would fail before the backup check
    monkeypatch.setattr(dbmod, "load_migrations", lambda: real + [(n + 1, "CREATE TABLE extra(x TEXT) STRICT;")])
    monkeypatch.setattr(dbmod, "LATEST_VERSION", n + 1)

    database = Database.open(path, ())
    try:
        assert path.with_name(path.name + f".pre-v{n + 1}").exists()
        assert await database.run(lambda c: c.execute("SELECT id FROM families").fetchall()) == [(7,)]
        assert await database.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0]) == n + 1
        assert await database.run(lambda c: "extra" in _tables(c))
    finally:
        database.close()


async def test_failing_migration_rolls_back_and_keeps_previous_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    first = Database.open(path, ())
    try:
        await first.run(lambda c: c.execute("INSERT INTO families (id, created_at) VALUES (7, 1)"))
    finally:
        first.close()

    real = dbmod.load_migrations()
    n = len(real)
    monkeypatch.setattr(dbmod, "load_migrations", lambda: real + [(n + 1, "CREATE TABLE bad(;")])
    monkeypatch.setattr(dbmod, "LATEST_VERSION", n + 1)

    with pytest.raises(sqlite3.Error):
        Database.open(path, ())

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == n
        assert c.execute("SELECT id FROM families").fetchall() == [(7,)]
        assert "bad" not in _tables(c)


# AC4.3 ----------------------------------------------------------------------------------------------

async def test_garbage_db_is_quarantined_with_side_files(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    path.write_bytes(b"not a database" * 100)
    path.with_name(path.name + "-wal").write_bytes(b"wal junk")
    path.with_name(path.name + "-shm").write_bytes(b"shm junk")
    path.with_name(path.name + "-journal").write_bytes(b"")

    with caplog.at_level(logging.ERROR):
        with pytest.raises(DatabaseRefused) as info:
            Database.open(path, ())

    assert info.value.reason == "quarantined"
    assert not path.exists()
    assert path.with_name("panel.db.corrupt").exists()
    assert path.with_name("panel.db.corrupt-wal").exists()
    assert path.with_name("panel.db.corrupt-shm").exists()
    assert path.with_name("panel.db.corrupt-journal").exists()
    assert not path.with_name("panel.db-wal").exists()
    assert not path.with_name("panel.db-journal").exists()
    records = [r for r in caplog.records if r.getMessage() == "db_quarantined"]
    assert records, "expected a db_quarantined record"
    assert all(str(tmp_path) not in r.getMessage() for r in caplog.records)


async def test_second_quarantine_uses_dot_corrupt_1_and_creates_no_db(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    path.write_bytes(b"first garbage" * 50)
    with pytest.raises(DatabaseRefused):
        Database.open(path, ())

    path.write_bytes(b"second garbage" * 50)
    with pytest.raises(DatabaseRefused) as info:
        Database.open(path, ())

    assert info.value.reason == "quarantined"
    assert path.with_name("panel.db.corrupt.1").exists()
    assert not path.exists()


async def test_integrity_failure_is_quarantined(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    monkeypatch.setattr(dbmod, "_integrity_ok", lambda conn: False)

    with caplog.at_level(logging.ERROR):
        with pytest.raises(DatabaseRefused) as info:
            Database.open(path, ())

    assert info.value.reason == "quarantined"
    assert not path.exists()
    assert path.with_name("panel.db.corrupt").exists()
    assert any(r.getMessage() == "db_quarantined" for r in caplog.records)
    assert all(str(tmp_path) not in r.getMessage() for r in caplog.records)


async def test_no_reset_after_quarantine_while_file_is_missing(tmp_path: Path,
                                                               caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    path.write_bytes(b"garbage" * 100)
    with pytest.raises(DatabaseRefused):
        Database.open(path, ())

    with caplog.at_level(logging.ERROR):
        with pytest.raises(DatabaseRefused) as info:
            Database.open(path, ())

    assert info.value.reason == "quarantined"
    assert not path.exists()
    assert any(r.getMessage() == "db_quarantine_pending" for r in caplog.records)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions")
async def test_unreadable_db_is_unavailable_not_quarantined(tmp_path: Path,
                                                            caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    path.chmod(0o000)
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(path, ())
        assert info.value.reason == "unavailable"
        assert path.exists()
        assert list(tmp_path.glob("panel.db.corrupt*")) == []
        assert any(r.getMessage() == "db_unavailable" for r in caplog.records)
    finally:
        path.chmod(0o600)


# AC4.4 ----------------------------------------------------------------------------------------------

async def test_newer_schema_is_refused_and_untouched(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("CREATE TABLE future(x)")
        c.execute("PRAGMA user_version = 99")
        c.commit()
    before_bytes = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    with caplog.at_level(logging.ERROR):
        with pytest.raises(DatabaseRefused) as info:
            Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert path.read_bytes() == before_bytes
    assert path.stat().st_mtime_ns == before_mtime
    assert list(tmp_path.glob("panel.db.corrupt*")) == []
    assert list(tmp_path.glob("panel.db.pre-v*")) == []
    assert any(r.getMessage() == "db_schema_newer" for r in caplog.records)


# run() transaction semantics -----------------------------------------------------------------------

async def test_run_rolls_back_when_fn_raises(db: Database) -> None:
    def insert_then_fail(c: sqlite3.Connection) -> None:
        c.execute("INSERT INTO families (id, created_at) VALUES (1, 1)")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await db.run(insert_then_fail)

    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM families").fetchone()[0]) == 0


async def test_concurrent_runs_both_complete_serialised(db: Database) -> None:
    def insert(family_id: int):
        def fn(c: sqlite3.Connection) -> int:
            c.execute("INSERT INTO families (id, created_at) VALUES (?, 1)", (family_id,))
            return family_id
        return fn

    results = await asyncio.wait_for(asyncio.gather(db.run(insert(1)), db.run(insert(2))), timeout=10)

    assert sorted(results) == [1, 2]
    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM families").fetchone()[0]) == 2


# Unwritable files, lock contention, hot journals, side effects ----------------------

requires_permissions = pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                                          reason="root ignores file permissions")


def _add_pending_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    real = dbmod.load_migrations()
    n = len(real)
    monkeypatch.setattr(dbmod, "load_migrations", lambda: real + [(n + 1, "CREATE TABLE extra(x TEXT) STRICT;")])
    monkeypatch.setattr(dbmod, "LATEST_VERSION", n + 1)


def _unavailable_codes(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [r.panel_fields.get("code") for r in caplog.records if r.getMessage() == "db_unavailable"]


@requires_permissions
async def test_read_only_db_file_is_unavailable_and_untouched(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(path, ())
        assert info.value.reason == "unavailable"
        assert path.read_bytes() == before
        assert list(tmp_path.glob("panel.db.corrupt*")) == []
        assert _unavailable_codes(caplog) == ["SQLITE_READONLY"]
    finally:
        path.chmod(0o600)


@requires_permissions
async def test_db_in_read_only_directory_is_unavailable_and_untouched(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    path = folder / "panel.db"
    Database.open(path, ()).close()
    before = path.read_bytes()
    folder.chmod(0o555)
    try:
        with pytest.raises(DatabaseRefused) as info:
            Database.open(path, ())
        assert info.value.reason == "unavailable"
        assert path.read_bytes() == before
        assert list(folder.glob("panel.db.corrupt*")) == []
    finally:
        folder.chmod(0o755)


@requires_permissions
async def test_refused_open_on_read_only_file_creates_no_side_files(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    path.chmod(0o444)
    try:
        with pytest.raises(DatabaseRefused) as info:
            Database.open(path, ())
        assert info.value.reason == "unavailable"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["panel.db"]
    finally:
        path.chmod(0o600)


@requires_permissions
async def test_fixing_only_the_db_mode_lets_the_next_start_succeed(tmp_path: Path) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    path.chmod(0o444)
    try:
        with pytest.raises(DatabaseRefused):
            Database.open(path, ())
    finally:
        path.chmod(0o600)
    reopened = Database.open(path, ())
    try:
        assert await reopened.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0]) == dbmod.LATEST_VERSION
    finally:
        reopened.close()


@requires_permissions
async def test_missing_db_in_read_only_directory_is_unavailable_and_nothing_is_created(
        tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    path = folder / "panel.db"
    folder.chmod(0o555)
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(path, ())
        assert info.value.reason == "unavailable"
        assert list(folder.iterdir()) == []
        assert _unavailable_codes(caplog) == ["SQLITE_READONLY"]
    finally:
        folder.chmod(0o755)


@requires_permissions
@pytest.mark.parametrize("mode", [0o600, 0o300], ids=["no-search-bit", "no-read-bit"])
@pytest.mark.parametrize("existing", [False, True], ids=["missing-db", "existing-db"])
async def test_data_dir_without_read_or_search_bit_is_unavailable_and_untouched(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, mode: int, existing: bool) -> None:
    folder = tmp_path / "data"
    folder.mkdir()
    path = folder / "panel.db"
    if existing:
        Database.open(path, ()).close()
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    folder.chmod(mode)
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(path, ())
        assert info.value.reason == "unavailable"
        assert _unavailable_codes(caplog) == ["SQLITE_CANTOPEN"]
    finally:
        folder.chmod(0o755)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


@requires_permissions
async def test_unreadable_data_dir_does_not_hide_a_quarantined_db(tmp_path: Path) -> None:
    # without the read bit the .corrupt* glob sees nothing; the open must refuse rather than create an empty DB
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "panel.db.corrupt").write_bytes(b"quarantined")
    folder.chmod(0o300)
    try:
        with pytest.raises(DatabaseRefused) as info:
            Database.open(folder / "panel.db", ())
        assert info.value.reason == "unavailable"
    finally:
        folder.chmod(0o755)
    assert sorted(p.name for p in folder.iterdir()) == ["panel.db.corrupt"]


@requires_permissions
async def test_missing_data_dir_under_unwritable_parent_is_unavailable(
        tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    parent.chmod(0o500)
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(parent / "data" / "panel.db", ())
        assert info.value.reason == "unavailable"
        assert _unavailable_codes(caplog) == ["SQLITE_CANTOPEN"]
    finally:
        parent.chmod(0o755)
    assert list(parent.iterdir()) == []


@pytest.mark.parametrize("pending", [False, True])
async def test_write_lock_held_by_another_connection_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    caplog: pytest.LogCaptureFixture,
                                                                    pending: bool) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    if pending:
        _add_pending_migration(monkeypatch)
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_SECONDS", 0.1)
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(path, ())
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert info.value.reason == "unavailable"
    assert _unavailable_codes(caplog) == ["SQLITE_BUSY"]


async def test_migration_lock_failure_maps_to_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                          caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    Database.open(path, ()).close()
    _add_pending_migration(monkeypatch)
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(dbmod, "_write_probe", lambda conn: None)   # reach the migration's own write lock
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with caplog.at_level(logging.ERROR):
            with pytest.raises(DatabaseRefused) as info:
                Database.open(path, ())
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert info.value.reason == "unavailable"
    assert _unavailable_codes(caplog) == ["SQLITE_BUSY"]


async def test_hot_rollback_journal_is_unavailable_and_not_quarantined(tmp_path: Path) -> None:
    """A rollback-journal DB left mid-transaction by a crash: a read-only inspect cannot roll the journal back."""
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    live = live_dir / "panel.db"
    with contextlib.closing(sqlite3.connect(live)) as c:
        c.execute("PRAGMA journal_mode = DELETE")
        c.execute("CREATE TABLE t(x)")
        c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(50)])
        c.commit()
    writer = sqlite3.connect(live, isolation_level=None)
    writer.execute("PRAGMA cache_size = 1")          # small cache: pages spill into the DB file mid-transaction
    writer.execute("BEGIN IMMEDIATE")
    writer.executemany("INSERT INTO t VALUES (?)", [("x" * 1000,) for _ in range(500)])
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    path = crashed / "panel.db"
    path.write_bytes(live.read_bytes())
    path.with_name("panel.db-journal").write_bytes(live.with_name("panel.db-journal").read_bytes())
    writer.execute("ROLLBACK")
    writer.close()

    with pytest.raises(DatabaseRefused) as info:
        Database.open(path, ())

    assert info.value.reason == "unavailable"
    assert list(crashed.glob("panel.db.corrupt*")) == []
    assert path.with_name("panel.db-journal").exists()


async def test_connect_closes_the_connection_when_setup_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def spy(*args, **kwargs) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    def failing_probe(conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("simulated failure after the PRAGMAs")

    monkeypatch.setattr(dbmod.sqlite3, "connect", spy)
    monkeypatch.setattr(dbmod, "_write_probe", failing_probe)
    with pytest.raises(sqlite3.OperationalError):
        Database._connect(tmp_path / "panel.db")

    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")                # closed: the failed setup did not leak it


async def test_backup_directory_is_fsynced_after_the_backup_is_written(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _make_legacy_v0(path)
    backup = path.with_name(path.name + ".pre-v1")
    real_fsync_dir = dbmod.fsync_dir
    seen: list[tuple[Path, bool]] = []

    def recording_fsync_dir(directory: Path) -> None:
        seen.append((directory, backup.exists()))
        real_fsync_dir(directory)

    monkeypatch.setattr(dbmod, "fsync_dir", recording_fsync_dir)
    Database.open(path, ()).close()

    assert (tmp_path, True) in seen


async def test_checkpoint_truncates_the_wal(db: Database, tmp_path: Path) -> None:
    wal = tmp_path / "d" / "panel.db-wal"
    await db.run(lambda c: c.execute("INSERT INTO families (id, created_at) VALUES (1, 1)"))
    await db.run(lambda c: c.execute("DELETE FROM families"))
    assert wal.stat().st_size > 0
    await db.checkpoint()
    assert wal.stat().st_size == 0


# Per-component migration sets (schema_versions) ------------------------------------------------------

TESTCOMP = MigrationSet("testcomp", "tests_migration_pkg")
TESTCOMP_SQL = "CREATE TABLE t_x (a INTEGER) STRICT;"


def _stub_testcomp(monkeypatch: pytest.MonkeyPatch) -> None:
    """The extra package is not a real resource, so its one migration is supplied here; the core is read as usual."""
    real = dbmod.load_migrations

    def fake(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
        if package == "tests_migration_pkg":
            return [(1, TESTCOMP_SQL)]
        return real(package, folder)

    monkeypatch.setattr(dbmod, "load_migrations", fake)


def _register_testcomp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register TESTCOMP so open_at can pin it through `extra`. Call _stub_testcomp's work first, or here."""
    monkeypatch.setattr(lamppost.app, "MIGRATION_SETS", (TESTCOMP,))
    _stub_testcomp(monkeypatch)


def _versions(path: Path) -> dict[str, int]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return dict(c.execute("SELECT component, version FROM schema_versions").fetchall())


def test_migration_set_rejects_core_and_bad_names() -> None:
    with pytest.raises(ValueError):
        MigrationSet("core", "tests_migration_pkg")
    with pytest.raises(ValueError):
        MigrationSet("Bad-Name", "tests_migration_pkg")


def test_v10_file_with_an_extra_set_gets_core_11_then_the_extra_set(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.v10_fixture import seed_v10

    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    _register_testcomp(monkeypatch)

    open_at(path, monkeypatch, core=11, extra={"testcomp": 1}).close()

    assert _versions(path) == {"core": 11, "testcomp": 1}
    assert path.with_name("panel.db.pre-v11").exists()
    assert list(tmp_path.glob("panel.db.pre-testcomp*")) == []
    with contextlib.closing(sqlite3.connect(path)) as c:
        assert "t_x" in _tables(c)


def test_core_11_file_with_an_extra_set_gets_only_the_extra_set_and_its_own_backup(tmp_path: Path,
                                                                                   monkeypatch: pytest.MonkeyPatch
                                                                                   ) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    _register_testcomp(monkeypatch)

    open_at(path, monkeypatch, core=11, extra={"testcomp": 1}).close()

    assert _versions(path) == {"core": 11, "testcomp": 1}
    assert path.with_name("panel.db.pre-testcomp-v1").exists()
    assert list(tmp_path.glob("panel.db.pre-v*")) == []


def test_component_unknown_to_this_build_is_refused_and_untouched(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    _register_testcomp(monkeypatch)
    open_at(path, monkeypatch, core=11, extra={"testcomp": 1}).close()
    before = (path.read_bytes(), path.stat().st_mtime_ns)

    with pytest.raises(DatabaseRefused) as info:
        Database.open(path, ())

    assert info.value.reason == "schema_newer"
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_extra_set_recorded_above_its_latest_is_refused_and_untouched(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    _register_testcomp(monkeypatch)
    open_at(path, monkeypatch, core=11, extra={"testcomp": 1}).close()
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("UPDATE schema_versions SET version = 2 WHERE component = 'testcomp'")
        c.commit()
    before = (path.read_bytes(), path.stat().st_mtime_ns)

    with pytest.raises(DatabaseRefused) as info:
        Database.open(path, (TESTCOMP,))

    assert info.value.reason == "schema_newer"
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_backup_log_names_the_component_it_backs_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    from tests.v10_fixture import seed_v10

    core_path = tmp_path / "core.db"
    seed_v10(core_path, monkeypatch)
    extra_path = tmp_path / "extra.db"
    open_at(extra_path, monkeypatch, core=11).close()
    _register_testcomp(monkeypatch)

    with caplog.at_level(logging.INFO):
        open_at(core_path, monkeypatch, core=11, extra={"testcomp": 1}).close()
        open_at(extra_path, monkeypatch, core=11, extra={"testcomp": 1}).close()

    backups = [getattr(r, FIELDS_ATTR) for r in caplog.records if r.getMessage() == "db_backup_written"]
    assert backups == [{"count": 11, "kind": "core"}, {"count": 1, "kind": "testcomp"}]


# The needs-extra-sets header ------------------------------------------------------------------------

def test_needs_extra_sets_is_read_from_the_header_block_only() -> None:
    assert dbmod._needs_extra_sets("-- needs-extra-sets\nCREATE TABLE t (a);\n")
    assert dbmod._needs_extra_sets("-- x\n-- needs-extra-sets  \n\nCREATE TABLE t (a);\n")
    # a later comment line, after the first statement, is not a header
    assert not dbmod._needs_extra_sets("CREATE TABLE t (a);\n-- needs-extra-sets\n")
    assert not dbmod._needs_extra_sets("-- needs-extra-sets now\nCREATE TABLE t (a);\n")
    assert not dbmod._needs_extra_sets("CREATE TABLE t (a);\n")


def test_only_the_core_12_migration_carries_needs_extra_sets() -> None:
    by_version = dict(dbmod.load_migrations())
    assert dbmod._needs_extra_sets(by_version[12])
    assert all(not dbmod._needs_extra_sets(by_version[v]) for v in range(1, 12))


def test_open_requires_an_explicit_extra_sets_argument(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        Database.open(tmp_path / "panel.db")          # type: ignore[call-arg]
    assert list(tmp_path.iterdir()) == []


# Ordered extra migrations and foreign-keys-off rebuilds (Task 7) -------------------------------------

AFTER_11 = "-- after-core: 11\n"
FK_OFF = "-- foreign-keys: off\n"
CORE_12_SQL = "CREATE TABLE t_core12 (a INTEGER) STRICT;"
TX_SQL = "CREATE TABLE t_x (a INTEGER) STRICT;\nINSERT INTO t_x (a) VALUES (1);"
DROP_TX_SQL = "DROP TABLE t_x;"


def _register(monkeypatch: pytest.MonkeyPatch, *, testcomp: tuple[tuple[int, str], ...],
              core_12: str | None = None) -> None:
    """Register TESTCOMP with the given migrations, and optionally add a fake core 12. Call after any seed_v10."""
    monkeypatch.setattr(lamppost.app, "MIGRATION_SETS", (TESTCOMP,))
    real = dbmod.load_migrations

    def fake(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
        if package == "tests_migration_pkg":
            return list(testcomp)
        found = real(package, folder)
        if package == "lamppost.store" and core_12 is not None:
            found = [(v, sql) for v, sql in found if v < 12] + [(12, core_12)]   # replaces the real core 12
        return found

    monkeypatch.setattr(dbmod, "load_migrations", fake)


def _order(caplog: pytest.LogCaptureFixture) -> list[tuple[str, int]]:
    fields = [getattr(r, FIELDS_ATTR) for r in caplog.records if r.getMessage() == "db_migrated"]
    return [(f["kind"], f["count"]) for f in fields]


def _raw_tables(path: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return _tables(c)


def test_tagged_extra_runs_right_after_its_core_version_on_a_v10_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                      caplog: pytest.LogCaptureFixture) -> None:
    from tests.v10_fixture import seed_v10

    path = tmp_path / "panel.db"
    seed_v10(path, monkeypatch)
    _register(monkeypatch, testcomp=((1, AFTER_11 + TX_SQL),), core_12=DROP_TX_SQL)

    with caplog.at_level(logging.INFO):
        open_at(path, monkeypatch, core=12, extra={"testcomp": 1}).close()

    assert _order(caplog) == [("core", 11), ("testcomp", 1), ("core", 12)]
    assert _versions(path) == {"core": 12, "testcomp": 1}
    assert "t_x" not in _raw_tables(path)


def test_tagged_extra_runs_in_the_same_order_on_a_fresh_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 caplog: pytest.LogCaptureFixture) -> None:
    _register(monkeypatch, testcomp=((1, AFTER_11 + TX_SQL),), core_12=DROP_TX_SQL)

    with caplog.at_level(logging.INFO):
        open_at(tmp_path / "panel.db", monkeypatch, core=12, extra={"testcomp": 1}).close()

    assert _order(caplog) == [("core", v) for v in range(1, 12)] + [("testcomp", 1), ("core", 12)]


def test_tagged_extra_pending_past_its_core_version_is_refused_and_untouched(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch,
                                                                             caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    _register(monkeypatch, testcomp=((1, AFTER_11 + TX_SQL),), core_12=CORE_12_SQL)
    open_at(path, monkeypatch, core=12).close()          # a build without the extra set upgraded the file
    before = (path.read_bytes(), path.stat().st_mtime_ns, set(tmp_path.iterdir()))

    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseRefused) as info:
        open_at(path, monkeypatch, core=12, extra={"testcomp": 1})

    assert info.value.reason == "unavailable"
    orders = [getattr(r, FIELDS_ATTR) for r in caplog.records if r.getMessage() == "db_migration_order"]
    assert orders == [{"kind": "testcomp", "code": 11}]
    assert (path.read_bytes(), path.stat().st_mtime_ns, set(tmp_path.iterdir())) == before


def test_untagged_extra_runs_after_the_last_core_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                         caplog: pytest.LogCaptureFixture) -> None:
    _register(monkeypatch, testcomp=((1, TX_SQL),), core_12=CORE_12_SQL)

    with caplog.at_level(logging.INFO):
        open_at(tmp_path / "panel.db", monkeypatch, core=12, extra={"testcomp": 1}).close()

    assert _order(caplog) == [("core", v) for v in range(1, 13)] + [("testcomp", 1)]


def test_after_core_below_11_is_rejected_by_load_migrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "lp_early_order_pkg"
    (package / "migrations").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "migrations" / "0001_early.sql").write_text(
        "-- after-core: 5\nCREATE TABLE t_e (a INTEGER) STRICT;\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))

    with pytest.raises(RuntimeError):
        dbmod.load_migrations("lp_early_order_pkg")


# Foreign-keys-off rebuilds. The parent has a CASCADE child and a RESTRICT child, both populated by an extra set
# that runs after core 11; core 12 rebuilds the parent.

FK_SETUP_SQL = (
    "CREATE TABLE t_parent (id INTEGER PRIMARY KEY) STRICT;\n"
    "CREATE TABLE t_cascade (id INTEGER PRIMARY KEY, parent_id INTEGER NOT NULL REFERENCES t_parent (id)"
    " ON DELETE CASCADE) STRICT;\n"
    "CREATE TABLE t_restrict (id INTEGER PRIMARY KEY, parent_id INTEGER NOT NULL REFERENCES t_parent (id)"
    " ON DELETE RESTRICT) STRICT;\n"
    "INSERT INTO t_parent (id) VALUES (1), (2);\n"
    "INSERT INTO t_cascade (id, parent_id) VALUES (10, 1), (11, 2);\n"
    "INSERT INTO t_restrict (id, parent_id) VALUES (20, 1), (21, 2);\n"
)
REBUILD_PARENT_SQL = (
    "CREATE TABLE t_parent_new (id INTEGER PRIMARY KEY) STRICT;\n"
    "INSERT INTO t_parent_new (id) SELECT id FROM t_parent;\n"
    "DROP TABLE t_parent;\n"
    "ALTER TABLE t_parent_new RENAME TO t_parent;\n"
)
DANGLING_REBUILD_SQL = REBUILD_PARENT_SQL.replace("SELECT id FROM t_parent;", "SELECT id FROM t_parent WHERE id <> 1;")


def _children(path: Path) -> tuple[list[tuple[int, ...]], list[tuple[int, ...]], list[tuple[int, ...]]]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return (c.execute("SELECT id FROM t_parent ORDER BY id").fetchall(),
                c.execute("SELECT id, parent_id FROM t_cascade ORDER BY id").fetchall(),
                c.execute("SELECT id, parent_id FROM t_restrict ORDER BY id").fetchall())


async def test_foreign_keys_off_rebuild_keeps_every_child_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    _register(monkeypatch, testcomp=((1, AFTER_11 + FK_SETUP_SQL),), core_12=FK_OFF + REBUILD_PARENT_SQL)

    database = open_at(path, monkeypatch, core=12, extra={"testcomp": 1})
    try:
        assert await database.run(lambda c: c.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        assert await database.run(lambda c: c.execute("PRAGMA foreign_key_check").fetchall()) == []
    finally:
        database.close()

    assert _children(path) == ([(1,), (2,)], [(10, 1), (11, 2)], [(20, 1), (21, 2)])
    assert _versions(path) == {"core": 12, "testcomp": 1}


def test_foreign_keys_off_rebuild_with_a_dangling_child_is_rolled_back(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch,
                                                                       caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    _register(monkeypatch, testcomp=((1, AFTER_11 + FK_SETUP_SQL),),
              core_12=FK_OFF + DANGLING_REBUILD_SQL)

    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError):
        open_at(path, monkeypatch, core=12, extra={"testcomp": 1})

    assert _children(path) == ([(1,), (2,)], [(10, 1), (11, 2)], [(20, 1), (21, 2)])
    assert _versions(path) == {"core": 11, "testcomp": 1}
    assert "t_parent_new" not in _raw_tables(path)
    fk = [getattr(r, FIELDS_ATTR) for r in caplog.records if r.getMessage() == "db_migration_fk_violation"]
    assert fk == [{"code": 12}]


def test_the_same_rebuild_without_the_header_fails_on_the_restrict_child(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _register(monkeypatch, testcomp=((1, AFTER_11 + FK_SETUP_SQL),), core_12=REBUILD_PARENT_SQL)

    with pytest.raises(sqlite3.IntegrityError):
        open_at(path, monkeypatch, core=12, extra={"testcomp": 1})

    assert _children(path) == ([(1,), (2,)], [(10, 1), (11, 2)], [(20, 1), (21, 2)])
    assert _versions(path) == {"core": 11, "testcomp": 1}


# A tagged migration pending exactly at its core version (the file was left at core N by a crash between the
# core and the extra commit, or by a Phase 2 build) must run; only a file past N is refused.

def test_fluxer_0001_runs_on_a_file_left_exactly_at_core_11(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.v10_fixture import COPY_CHANNEL, GAMES_CHANNEL, HASH, seed_v10

    path = tmp_path / "panel.db"
    rows = seed_v10(path, monkeypatch)
    open_at(path, monkeypatch, core=11).close()          # core 11 without the fluxer set, as a crash leaves it

    open_at(path, monkeypatch, core=13, extra={"fluxer": 2}).close()   # both fluxer migrations, then core 12 and 13

    with contextlib.closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone() == (13,)
        assert c.execute("SELECT card_id, channel_id, message_id, rendered_hash FROM fluxer_card_message"
                         ).fetchall() == [(rows.card_id, GAMES_CHANNEL, rows.card_message_id, HASH)]
        assert c.execute("SELECT sub_id, message_id, content_hash FROM fluxer_copy_message").fetchall() == [
            (rows.sub_id, rows.copy_message_id, HASH)]
        assert c.execute("SELECT id, channel_id, message_id, content_hash FROM fluxer_board_message"
                         ).fetchall() == [(1, GAMES_CHANNEL, rows.board_message_id, HASH)]
        assert c.execute("SELECT channel_id FROM card_subscription WHERE id = ?", (rows.sub_id,)).fetchone() == (
            COPY_CHANNEL,)
        assert dict(c.execute("SELECT component, version FROM schema_versions").fetchall()) == {
            "core": 13, "fluxer": 2}


def test_tagged_extra_pending_exactly_at_its_core_version_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                               caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "panel.db"
    open_at(path, monkeypatch, core=11).close()
    _register(monkeypatch, testcomp=((1, AFTER_11 + TX_SQL),))

    with caplog.at_level(logging.INFO):
        open_at(path, monkeypatch, core=11, extra={"testcomp": 1}).close()

    assert _order(caplog) == [("testcomp", 1)]
    assert _versions(path) == {"core": 11, "testcomp": 1}
    assert "t_x" in _raw_tables(path)
