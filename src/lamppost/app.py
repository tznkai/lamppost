# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Composition root: the store and the adapter registry. Adapters register here with one line each."""

from __future__ import annotations

from pathlib import Path

from lamppost.store.db import Database, MigrationSet

# One line per adapter that owns tables. The adapter's migrations are package resources of its own package.
MIGRATION_SETS: tuple[MigrationSet, ...] = (MigrationSet("fluxer", "lamppost_fluxer"),)


def open_database(path: Path) -> Database:
    return Database.open(path, MIGRATION_SETS)
