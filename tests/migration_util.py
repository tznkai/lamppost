# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opens a database with its migrations pinned to an earlier schema, for migration tests.

A migration test pins to the version whose schema its assertions describe, never the latest, so it keeps passing when
the next migration lands.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

import lamppost.app
import lamppost.store.db as dbmod
from lamppost.store.db import Database


def open_at(path: Path, monkeypatch: pytest.MonkeyPatch, *, core: int, extra: Mapping[str, int] = {}) -> Database:
    """Open `path` with core pinned to its first `core` migrations, and each registered set named in `extra` pinned to
    its first N migrations. Registered sets not named in `extra` are left out. An unknown key raises ValueError.
    The patches last only for this call."""
    registered = {s.component: s for s in lamppost.app.MIGRATION_SETS}
    unknown = sorted(set(extra) - set(registered))
    if unknown:
        raise ValueError(f"not a registered migration set: {unknown}")
    chosen = tuple(s for s in lamppost.app.MIGRATION_SETS if s.component in extra)
    pins = {("lamppost.store", "migrations"): core}
    for component, count in extra.items():
        pins[(registered[component].package, registered[component].folder)] = count
    real_load = dbmod.load_migrations

    def pinned(package: str = "lamppost.store", folder: str = "migrations") -> list[tuple[int, str]]:
        return real_load(package, folder)[:pins[(package, folder)]]

    with monkeypatch.context() as m:
        m.setattr(dbmod, "load_migrations", pinned)
        m.setattr(dbmod, "LATEST_VERSION", core)
        return Database.open(path, chosen)
