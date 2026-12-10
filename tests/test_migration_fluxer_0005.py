# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fluxer component's fifth migration: the stored weekly heatmap of each card (one PNG per card) and the fallback
image message of each surface (the home card, sub_id 0, or a copy). Both tables are keyed by card, so deleting a card
removes them. The fallback table's sub_id has no foreign key, because 0 means the home card, so the store cleans it up
itself. The migration is untagged: it runs after the last core version, as the Fluxer migrations before it do."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from tests.migration_util import open_at
from tests.v10_fixture import seed_v10

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _migrate_to(path: Path, monkeypatch: pytest.MonkeyPatch, fluxer: int) -> None:
    open_at(path, monkeypatch, core=16, extra={"fluxer": fluxer}).close()


def _at_fluxer_4(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_v10(path, monkeypatch)
    _migrate_to(path, monkeypatch, 4)


def _connect(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = ON")
    return c


def _columns(path: Path, table: str) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as c:
        return c.execute(f"PRAGMA table_info({table})").fetchall()


def test_both_heatmap_tables_exist_with_their_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_fluxer_4(path, monkeypatch)

    _migrate_to(path, monkeypatch, 5)

    assert [row[1] for row in _columns(path, "fluxer_heatmap")] == ["card_id", "week_start", "png"]
    assert [row[1] for row in _columns(path, "fluxer_heatmap_fallback")] == ["card_id", "sub_id", "channel_id",
                                                                           "message_id"]
    with contextlib.closing(sqlite3.connect(path)) as c:
        versions = dict(c.execute("SELECT component, version FROM schema_versions").fetchall())
    assert versions == {"core": 16, "fluxer": 5}


def test_one_png_is_kept_per_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_fluxer_4(path, monkeypatch)
    _migrate_to(path, monkeypatch, 5)
    with contextlib.closing(_connect(path)) as c:
        c.execute("INSERT INTO fluxer_heatmap (card_id, week_start, png) VALUES (1, '2026-11-23', ?)", (PNG,))
        c.commit()
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO fluxer_heatmap (card_id, week_start, png) VALUES (1, '2026-11-30', ?)", (PNG,))


def test_a_png_must_be_between_eight_bytes_and_eight_mebibytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_fluxer_4(path, monkeypatch)
    _migrate_to(path, monkeypatch, 5)
    with contextlib.closing(_connect(path)) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO fluxer_heatmap (card_id, week_start, png) VALUES (1, '2026-11-23', ?)", (b"tiny",))
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO fluxer_heatmap (card_id, week_start, png) VALUES (1, '2026-11-23', ?)",
                      (b"\x00" * (8 * 1024 * 1024 + 1),))


def test_one_fallback_per_card_and_surface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_fluxer_4(path, monkeypatch)
    _migrate_to(path, monkeypatch, 5)
    with contextlib.closing(_connect(path)) as c:
        c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                  "VALUES (1, 0, '3001', '6001')")
        c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                  "VALUES (1, 2, '3002', '6002')")
        c.commit()
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                      "VALUES (1, 0, '3001', '6003')")


def test_a_fallback_message_id_is_unique_and_a_digit_string(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_fluxer_4(path, monkeypatch)
    _migrate_to(path, monkeypatch, 5)
    with contextlib.closing(_connect(path)) as c:
        c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                  "VALUES (1, 0, '3001', '6001')")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                      "VALUES (1, 3, '3001', '6001')")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                      "VALUES (1, 4, '3001', 'x6004')")


def test_deleting_a_card_removes_its_heatmap_and_fallbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "panel.db"
    _at_fluxer_4(path, monkeypatch)
    _migrate_to(path, monkeypatch, 5)
    with contextlib.closing(_connect(path)) as c:
        c.execute("INSERT INTO cards (id, title, created_by, created_at, updated_at, state) "
                  "VALUES (9, 'Scratch', '1001', 1, 1, 'draft')")
        c.execute("INSERT INTO fluxer_heatmap (card_id, week_start, png) VALUES (9, '2026-11-23', ?)", (PNG,))
        c.execute("INSERT INTO fluxer_heatmap_fallback (card_id, sub_id, channel_id, message_id) "
                  "VALUES (9, 0, '3001', '6001')")
        c.commit()
        c.execute("DELETE FROM cards WHERE id = 9")
        c.commit()
        assert c.execute("SELECT COUNT(*) FROM fluxer_heatmap").fetchone() == (0,)
        assert c.execute("SELECT COUNT(*) FROM fluxer_heatmap_fallback").fetchone() == (0,)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
