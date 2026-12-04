# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The panel database: one serialised SQLite connection, safe startup (quarantine, refusal, backup) and migrations."""

from __future__ import annotations

import asyncio
import contextlib
import glob
import importlib.resources
import logging
import os
import re
import sqlite3
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from lamppost.store.fsutil import fsync_dir, next_free_path, quarantine_target
from lamppost.logs import log_event

log = logging.getLogger(__name__)
_MIGRATION = re.compile(r"([0-9]{4})_[a-z0-9_]+\.sql")
_COMPONENT = re.compile(r"[a-z][a-z0-9_]*")
_AFTER_CORE = re.compile(r"-- after-core: ([1-9][0-9]*)")
_FOREIGN_KEYS_OFF = "-- foreign-keys: off"
_NEEDS_EXTRA_SETS = "-- needs-extra-sets"
CORE = "core"
SCHEMA_VERSIONS_SINCE = 11   # the core version that creates schema_versions
SIDE_FILES = ("-wal", "-shm", "-journal")
# How long a connection waits for another connection's write lock before the panel refuses (db_unavailable).
BUSY_TIMEOUT_SECONDS = 5.0


class DatabaseRefused(Exception):
    """Startup must stop with exit 3. `reason` is 'quarantined', 'schema_newer' or 'unavailable'; no path in the text."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"database refused: {reason}")
        self.reason = reason


def _header_lines(sql: str) -> list[str]:
    """The comment lines before the first statement, each with its trailing whitespace removed."""
    headers = []
    for line in sql.splitlines():
        stripped = line.rstrip()
        if not stripped:
            continue
        if not stripped.startswith("--"):
            break
        headers.append(stripped)
    return headers


def _after_core(sql: str) -> int | None:
    """N from a `-- after-core: N` header, or None when the migration is untagged."""
    for line in _header_lines(sql):
        m = _AFTER_CORE.fullmatch(line)
        if m:
            return int(m.group(1))
    return None


def _foreign_keys_off(sql: str) -> bool:
    return _FOREIGN_KEYS_OFF in _header_lines(sql)


def _needs_extra_sets(sql: str) -> bool:
    """True when a `-- needs-extra-sets` header marks a core migration that reads data an extra set must copy first.
    The runner refuses to run it on a file that holds data unless the caller passes its extra sets."""
    return _NEEDS_EXTRA_SETS in _header_lines(sql)


def load_migrations(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
    """[(version, sql)] sorted, read from `folder` inside `package`; versions must be 1..N with no gaps, and an
    `after-core` tag must name core 11 or later (raises RuntimeError otherwise)."""
    found = []
    for entry in importlib.resources.files(package).joinpath(folder).iterdir():
        m = _MIGRATION.fullmatch(entry.name)
        if m:
            found.append((int(m.group(1)), entry.read_text("utf-8")))
    found.sort()
    if [v for v, _ in found] != list(range(1, len(found) + 1)):
        raise RuntimeError("migration versions must be contiguous from 1")
    for _, sql in found:
        after = _after_core(sql)
        if after is not None and after < SCHEMA_VERSIONS_SINCE:
            raise RuntimeError(f"after-core must be at least {SCHEMA_VERSIONS_SINCE}")
    return found


LATEST_VERSION = len(load_migrations())


@dataclass(frozen=True)
class MigrationSet:
    """One component's numbered migrations, found as package resources. `component` is interpolated into the
    version SQL, so it must match _COMPONENT."""
    component: str
    package: str
    folder: str = "migrations"

    def __post_init__(self) -> None:
        if not _COMPONENT.fullmatch(self.component) or self.component == CORE:
            raise ValueError("bad component name")


def _integrity_ok(conn: sqlite3.Connection) -> bool:
    return conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


_CORRUPT_CODES = frozenset({sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT})
# Primary codes that mean "this process cannot use the file right now", not "the file is damaged".
_UNAVAILABLE_CODES = frozenset({sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN,
                                sqlite3.SQLITE_BUSY, sqlite3.SQLITE_PERM})


def _primary_code(exc: sqlite3.Error) -> int:
    # compare the primary code: extended codes such as SQLITE_CORRUPT_INDEX (779) & 0xFF == SQLITE_CORRUPT
    return getattr(exc, "sqlite_errorcode", 0) & 0xFF


def _refuse_unavailable(code: str) -> DatabaseRefused:
    """Log db_unavailable with a SQLite error name (no path, no message) and build the refusal."""
    log_event(log, "db_unavailable", level=logging.ERROR, code=code)
    return DatabaseRefused("unavailable")


def _unavailable(exc: sqlite3.Error) -> DatabaseRefused:
    return _refuse_unavailable(getattr(exc, "sqlite_errorname", "unknown"))


def _check_directory(folder: Path) -> None:
    """Refuse unless the data directory is readable, writable and searchable. Runs before any lookup in it.

    The search bit is needed to reach any file in the directory: without it Path.exists() raises EACCES. The read
    bit is needed by the .corrupt* glob, which returns nothing (and raises nothing) on an unreadable directory, so
    a quarantined DB would be invisible and a fresh empty one could be created. SQLite itself needs only write and
    search, so the read bit is required on purpose. The write bit creates the DB, -wal and -shm files.
    """
    if not os.access(folder, os.R_OK | os.X_OK):
        raise _refuse_unavailable("SQLITE_CANTOPEN")
    if not os.access(folder, os.W_OK):
        raise _refuse_unavailable("SQLITE_READONLY")


def _check_writable(path: Path) -> None:
    """Refuse before SQLite creates any side file when the existing DB file is already unusable.

    SQLite creates -wal and -shm with the DB file's mode, and even the read-only _inspect connection creates
    them for a WAL-mode DB, so this runs before _inspect. A refused start then leaves no side files behind.
    The trade-off: a corrupt file that is also unwritable is refused as unavailable rather than quarantined;
    the file is untouched until the operator fixes its permissions. os.access is only a pre-check: the write
    probe in _connect stays the authoritative test. The directory is checked first, by _check_directory.
    """
    if path.exists():
        if not os.access(path, os.R_OK):
            raise _refuse_unavailable("SQLITE_CANTOPEN")
        if not os.access(path, os.W_OK):
            raise _refuse_unavailable("SQLITE_READONLY")


def _inspect(path: Path) -> tuple[bool, dict[str, int]]:
    """(healthy, versions) from a read-only connection; never modifies the file. `versions` maps each component to
    its recorded version. The core version is the schema_versions row when that table exists, else user_version.

    Only real corruption (integrity not ok, SQLITE_NOTADB, SQLITE_CORRUPT) returns healthy=False and leads to
    quarantine. Any other SQLite error (permissions, locked, a hot rollback journal that needs a write to roll
    back) raises DatabaseRefused("unavailable") and leaves the file where it is.
    """
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            if not _integrity_ok(conn):
                return False, {}
            versions = {CORE: conn.execute("PRAGMA user_version").fetchone()[0]}
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_versions'").fetchone()
            if has_table:
                versions.update(conn.execute("SELECT component, version FROM schema_versions").fetchall())
            return True, versions
    except sqlite3.Error as exc:
        if _primary_code(exc) in _CORRUPT_CODES:
            return False, {}
        raise _unavailable(exc) from None


def _check_not_newer(versions: dict[str, int], extra_sets: Sequence[MigrationSet]) -> None:
    """Refuse a file a newer build wrote: an unknown component, or any version above that component's latest. The
    file is not touched on this path."""
    sets = {s.component: s for s in extra_sets}
    for component, version in versions.items():
        if component == CORE:
            latest = LATEST_VERSION
        elif component in sets:
            latest = len(load_migrations(sets[component].package, sets[component].folder))
        else:
            latest = -1     # a component this build does not know about
        if version > latest:
            log_event(log, "db_schema_newer", level=logging.ERROR, count=version, kind=component)
            raise DatabaseRefused("schema_newer")


def _migration_plan(current: dict[str, int], extra_sets: Sequence[MigrationSet]
                    ) -> list[tuple[str, int, str]]:
    """(component, version, sql) for every pending migration. Core versions run in order. An extra migration tagged
    `-- after-core: N` runs right after core N; untagged extra migrations run after the last core version, in registry
    order. Each script carries its version SQL. Core versions set user_version, and from SCHEMA_VERSIONS_SINCE on also
    record the core row. An extra set records only its own row, which needs core at or above SCHEMA_VERSIONS_SINCE:
    core runs first, so that holds by the time an extra set's row is written.

    A tagged extra migration still pending while core is already past N cannot be ordered: that happens only when a
    build without the extra set upgraded the file. It is refused here, before any backup or write.

    A core migration with a `-- needs-extra-sets` header is refused here too when the file holds data (core_done > 0)
    and no extra sets are passed: its copy into the extra set's tables would never run. A fresh file holds no data
    and is not refused."""
    core_all = load_migrations()
    core_done = current.get(CORE, 0)
    core_pending = [(v, sql) for v, sql in core_all if v > core_done]
    if not extra_sets and core_done > 0:
        for version, sql in core_pending:
            if _needs_extra_sets(sql):
                log_event(log, "db_migration_order", level=logging.ERROR, kind=CORE, code=version)
                raise DatabaseRefused("unavailable")
    final_core = max([core_done] + [v for v, _ in core_pending])
    if extra_sets and final_core < SCHEMA_VERSIONS_SINCE:
        raise RuntimeError("an extra set needs schema_versions, which core 11 creates")
    tagged: dict[int, list[tuple[str, int, str]]] = {}
    untagged: list[tuple[str, int, str]] = []
    for extra in extra_sets:
        done = current.get(extra.component, 0)
        for version, sql in load_migrations(extra.package, extra.folder):
            if version <= done:
                continue
            entry = (extra.component, version, f"{sql}\n{_record_sql(extra.component, version)}")
            after = _after_core(sql)
            if after is None:
                untagged.append(entry)
                continue
            if after > len(core_all):
                raise RuntimeError("after-core names a core version this build does not have")
            if after < core_done:
                log_event(log, "db_migration_order", level=logging.ERROR, kind=extra.component, code=after)
                raise DatabaseRefused("unavailable")
            tagged.setdefault(after, []).append(entry)
    # a tagged migration at core_done is still pending when the file sits exactly at that core version: it goes first
    plan: list[tuple[str, int, str]] = list(tagged.pop(core_done, []))
    for version, sql in core_pending:
        version_sql = f"PRAGMA user_version = {version};"
        if version >= SCHEMA_VERSIONS_SINCE:
            version_sql += _record_sql(CORE, version)
        plan.append((CORE, version, f"{sql}\n{version_sql}"))
        plan.extend(tagged.pop(version, []))
    return plan + untagged


def _record_sql(component: str, version: int) -> str:
    # component matches _COMPONENT (validated by MigrationSet, or the constant CORE), so it is safe to interpolate
    return (f"INSERT INTO schema_versions (component, version) VALUES ('{component}', {version}) "
            "ON CONFLICT (component) DO UPDATE SET version = excluded.version;")


def _write_probe(conn: sqlite3.Connection) -> None:
    """Prove the file can be written and its write lock taken, without changing anything.

    A file that is not writable opens silently read-only, and BEGIN IMMEDIATE alone can still succeed on it,
    so the probe attempts a write (the same user_version it read) and always rolls back. Nothing is committed,
    so neither the DB file nor the WAL changes.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.execute(f"PRAGMA user_version = {int(version)}")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")


def _quarantine(path: Path) -> None:
    target = quarantine_target(path)
    os.replace(path, target)
    for side in SIDE_FILES:
        extra = path.with_name(path.name + side)
        if extra.exists():
            os.replace(extra, target.with_name(target.name + side))
    fsync_dir(path.parent)


class Database:
    def __init__(self, conn: sqlite3.Connection, executor: ThreadPoolExecutor) -> None:
        self._conn = conn
        self._executor = executor

    @classmethod
    def open(cls, path: Path, extra_sets: Sequence[MigrationSet]) -> Database:
        """Open and migrate `path`. `extra_sets` is required: every caller states the adapter sets it needs, and a
        caller with none passes `()` on purpose. Core migrations that copy data out for an adapter (`-- needs-extra-sets`)
        are refused on a file with data unless their set is passed."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            # a missing data directory under a parent this process cannot write: db_unavailable, not exit 1.
            # Other mkdir failures (e.g. a parent that is a file) stay unexpected errors, exit 1.
            raise _refuse_unavailable("SQLITE_CANTOPEN") from None
        _check_directory(path.parent)
        existed = path.exists()
        versions: dict[str, int] = {}
        if not existed and any(path.parent.glob(glob.escape(path.name) + ".corrupt*")):
            # a previous start quarantined the DB: never silently replace it with an empty one
            log_event(log, "db_quarantine_pending", level=logging.ERROR)
            raise DatabaseRefused("quarantined")
        _check_writable(path)
        if existed:
            healthy, versions = _inspect(path)
            if not healthy:
                _quarantine(path)
                log_event(log, "db_quarantined", level=logging.ERROR)
                raise DatabaseRefused("quarantined")
            _check_not_newer(versions, extra_sets)
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="panel-db")
        try:
            conn = executor.submit(cls._connect, path).result()
        except BaseException as exc:
            executor.shutdown(wait=True)
            if isinstance(exc, sqlite3.Error) and _primary_code(exc) in _UNAVAILABLE_CODES:
                raise _unavailable(exc) from None
            raise
        db = cls(conn, executor)
        try:
            executor.submit(db._migrate, path, versions, existed, extra_sets).result()
        except BaseException as exc:
            db.close()
            if isinstance(exc, sqlite3.Error) and _primary_code(exc) in _UNAVAILABLE_CODES:
                raise _unavailable(exc) from None
            raise
        return db

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=BUSY_TIMEOUT_SECONDS)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA secure_delete = ON")
            _write_probe(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    def _migrate(self, path: Path, current: dict[str, int], existed: bool,
                 extra_sets: Sequence[MigrationSet] = ()) -> None:
        plan = _migration_plan(current, extra_sets)
        if not plan:
            return
        if existed:
            # one backup per run, named for the first pending migration: .pre-v<N> for core, .pre-<component>-v<N> else
            component, first, _ = plan[0]
            suffix = f".pre-v{first}" if component == CORE else f".pre-{component}-v{first}"
            backup_path = next_free_path(path, suffix)
            dest = sqlite3.connect(backup_path)
            try:
                self._conn.backup(dest)
            finally:
                dest.close()
            fsync_dir(path.parent)      # the backup's directory entry must survive a crash before the migration commits
            log_event(log, "db_backup_written", count=first, kind=component)
        for component, version, sql in plan:
            if _foreign_keys_off(sql):
                self._run_with_foreign_keys_off(version, sql)
            else:
                try:
                    self._conn.executescript(f"BEGIN IMMEDIATE;\n{sql}\nCOMMIT;")
                except BaseException:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise
            log_event(log, "db_migrated", count=version, kind=component)

    def _run_with_foreign_keys_off(self, version: int, sql: str) -> None:
        """A table rebuild with foreign keys off (the `-- foreign-keys: off` header). The pragma cannot change inside a
        transaction, so it is set first. The script stays in one open transaction; it commits only when
        foreign_key_check finds nothing, and otherwise rolls back. Foreign keys go back on in every case."""
        conn = self._conn
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.executescript(f"BEGIN IMMEDIATE;\n{sql}")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                conn.execute("ROLLBACK")
                log_event(log, "db_migration_fk_violation", level=logging.ERROR, code=version)
                raise RuntimeError("migration left a foreign key violation")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

    async def run[T](self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run fn(conn) in one transaction on the DB thread; commit on return, roll back on any exception."""
        return await asyncio.get_running_loop().run_in_executor(self._executor, self._transaction, fn)

    def _transaction[T](self, fn: Callable[[sqlite3.Connection], T]) -> T:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            result = fn(self._conn)
            self._conn.execute("COMMIT")
        except BaseException:
            # SQLite may already have rolled back; an unconditional ROLLBACK would mask the real error,
            # and a failed COMMIT must not leave the connection stuck inside a transaction
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        return result

    async def checkpoint(self) -> None:
        """Flush and truncate the WAL (outside any transaction) so deleted rows don't linger in it."""
        await asyncio.get_running_loop().run_in_executor(
            self._executor, lambda: self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall())

    def close(self) -> None:
        """Waits for the running job (a transaction finishes or rolls back), then closes the connection."""
        self._executor.submit(self._conn.close).result()
        self._executor.shutdown(wait=True)
