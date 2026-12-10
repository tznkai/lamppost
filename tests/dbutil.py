# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test helper: a database with every registered migration set, as the composition root opens it."""

from __future__ import annotations

from pathlib import Path

from lamppost.app import open_database
from lamppost.store.db import Database


def open_test_db(path: Path) -> Database:
    return open_database(path)
