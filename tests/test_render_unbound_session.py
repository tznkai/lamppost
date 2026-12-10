# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stored session with no message binding renders its next-session line without a jump link. Between a session's
store and its show, and after a failed show before its row is removed, the server tick can read such a row."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from lamppost.domain import cards, sessions
from lamppost.store.db import Database
from lamppost_fluxer import bindings, render, text
from tests.dbutil import open_test_db
from tests.test_render import INSTANCE, fields_of, make_card

NOW = 1_800_000_000
HOUR = 3600
GUILD = "3001"
CHANNEL = "3002"
MESSAGE = "5101"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = open_test_db(tmp_path / "panel.db")
    try:
        yield database
    finally:
        database.close()


def _seed(c: sqlite3.Connection, *, bind: bool) -> tuple[cards.Card, int]:
    card_id = c.execute("INSERT INTO cards (title, slug, created_by, created_at, updated_at, state) "
                        "VALUES ('Game', 'game', '1001', 1, 1, 'live')").lastrowid
    session_id = sessions.add(c, card_id=card_id, guild_id=GUILD, channel_id=CHANNEL, starts_at=NOW + 2 * HOUR,
                              ends_at=NOW + 3 * HOUR, proposer_id="1001", now=NOW)
    if bind:
        bindings.set_session_message(c, session_id, MESSAGE)
    card = cards.get_by_id(c, card_id)
    assert card is not None
    return card, session_id


async def _next_line(db: Database, *, bind: bool) -> tuple[render.NextSession, int]:
    def read(c: sqlite3.Connection) -> render.NextSession:
        card, _ = _seed(c, bind=bind)
        view = sessions.next_session_view(c, card, NOW)
        assert view is not None
        return render.next_session_for_render(c, view, None)
    line = await db.run(read)
    return line, NOW


async def test_an_unbound_session_renders_without_a_jump_but_keeps_its_time_and_count(db: Database) -> None:
    line, _ = await _next_line(db, bind=False)

    assert line.jump is None
    assert line.starts_at == NOW + 2 * HOUR
    assert line.going == 1
    embed = render.render_embed(_card_for_embed(), None, None, instance_url=INSTANCE, next_session=line)
    value = fields_of(embed)[text.FIELD_NEXT_SESSION]
    assert value == text.NEXT_SESSION.format(ts=NOW + 2 * HOUR, going=1)
    assert "](" not in value


async def test_a_bound_session_keeps_its_jump_link(db: Database) -> None:
    line, _ = await _next_line(db, bind=True)

    assert line.jump == (GUILD, CHANNEL, MESSAGE)


def _card_for_embed():
    return make_card()
