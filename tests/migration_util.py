# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opens a database with its core migrations pinned to an earlier schema, for migration tests.

A migration test for version N uses `open_at(..., core=N)`, so it never runs the migrations that land after N.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import lamppost.store.db as dbmod
from lamppost.store.db import Database


def open_at(path: Path, monkeypatch: pytest.MonkeyPatch, *, core: int) -> Database:
    """Open `path` with the core migrations stopped at `core`. The patches last only for this call."""
    real_load = dbmod.load_migrations

    def pinned(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
        return real_load(package, folder)[:core]

    with monkeypatch.context() as m:
        m.setattr(dbmod, "load_migrations", pinned)
        m.setattr(dbmod, "LATEST_VERSION", core)
        return Database.open(path)
