# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The startup cleanup of unbound open polls: a poll stored but never shown (a crash between the store and the bind, or a
failed undo) has no message, and nothing else can reach it. `bindings.clear_unbound_open_polls` deletes those rows, and
`__main__.clear_unbound_polls` runs it once at startup, before the gateway, and logs poll ids only."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import lamppost_fluxer.__main__ as panel_main
from lamppost.domain import cards, polls
from lamppost.logs import FIELDS_ATTR
from lamppost.store.db import Database
from lamppost_fluxer import bindings
from tests.dbutil import open_test_db

GUILD = "2001"
CHANNEL = "3200"
STARTER = "6201"
VOTER = "6202"
ADMIN = "1001"
NOW = 1_800_000_000
CLOSES = NOW + 86_400


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = open_test_db(tmp_path / "unbound.db")
    try:
        yield database
    finally:
        database.close()


def _card(conn: Any, slug: str) -> int:
    card = cards.create_card(conn, slug=slug, title=slug.title(), author_id=ADMIN, now=1)
    cards.set_state(conn, card, "live", 1)
    return card


def _store(conn: Any, card_id: int, *, kind: str = "approval", parent: int | None = None,
           message_id: str | None = None) -> int:
    """A poll stored the way the adapter stores it, with one ballot. It is bound only when `message_id` is given."""
    fields: dict[str, Any] = dict(card_id=card_id, guild_id=GUILD, channel_id=CHANNEL, starter_id=STARTER, kind=kind,
                                  parent_poll_id=parent, now=NOW, closes_at=CLOSES, ballot_size=6,
                                  options=[(NOW + 7200, "offered")], recipients=[VOTER])
    poll_id = polls.create(conn, **fields)
    assert poll_id is not None
    if message_id is not None:
        bindings.set_poll_message(conn, poll_id, message_id)
    return poll_id


async def test_an_unbound_open_poll_is_deleted_with_its_ballots_and_a_bound_one_is_kept(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        return (_store(conn, _card(conn, "alpha"), message_id="7001"), _store(conn, _card(conn, "beta")))

    bound, unbound = await db.run(seed)

    assert await db.run(bindings.clear_unbound_open_polls) == [unbound]
    assert await db.run(lambda c: polls.get(c, unbound)) is None
    assert await db.run(lambda c: polls.ballot(c, unbound, VOTER)) is None
    assert await db.run(lambda c: polls.get(c, bound)) is not None
    assert await db.run(lambda c: bindings.poll_message(c, bound)) == "7001"


async def test_a_closed_poll_with_no_message_is_left_alone(db: Database) -> None:
    def seed(conn: Any) -> int:
        poll = _store(conn, _card(conn, "alpha"))
        polls.close_if_open(conn, poll, now=NOW + 1, outcome="none", winner_option_id=None)
        return poll

    closed = await db.run(seed)

    assert await db.run(bindings.clear_unbound_open_polls) == []
    assert await db.run(lambda c: polls.get(c, closed)) is not None


async def test_a_runoff_child_removed_at_startup_leaves_its_parent_and_a_new_runoff_can_start(db: Database) -> None:
    def seed(conn: Any) -> tuple[int, int]:
        card = _card(conn, "alpha")
        parent = _store(conn, card, message_id="7001")
        polls.close_if_open(conn, parent, now=NOW + 1, outcome="winner", winner_option_id=1)
        child = _store(conn, card, kind="runoff", parent=parent)
        return parent, child

    parent, child = await db.run(seed)
    assert await db.run(lambda c: polls.child_of(c, parent)) is not None

    assert await db.run(bindings.clear_unbound_open_polls) == [child]

    after = await db.run(lambda c: polls.get(c, parent))
    assert after is not None and (after.state, after.outcome, after.winner_option_id) == ("closed", "winner", 1)
    assert await db.run(lambda c: polls.child_of(c, parent)) is None
    assert await db.run(lambda c: bindings.poll_message(c, parent)) == "7001"
    replacement = await db.run(lambda c: polls.create(
        c, card_id=after.card_id, guild_id=GUILD, channel_id=CHANNEL, starter_id=STARTER, kind="runoff",
        parent_poll_id=parent, now=NOW, closes_at=CLOSES, ballot_size=6, options=[(NOW + 7200, "offered")],
        recipients=[VOTER]))
    # Poll ids are not AUTOINCREMENT, so the deleted child's id can come back: nothing references a removed poll, so that is safe.
    assert replacement is not None


async def test_the_startup_log_names_poll_ids_and_never_a_user(db: Database, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    unbound = await db.run(lambda c: _store(c, _card(c, "alpha")))

    await panel_main.clear_unbound_polls(db)

    cleared = [getattr(r, FIELDS_ATTR, {}) for r in caplog.records if r.getMessage() == "poll_unbound_cleared"]
    assert cleared == [{"poll_id": unbound}]
    logged = repr([(r.getMessage(), getattr(r, FIELDS_ATTR, {})) for r in caplog.records])
    assert STARTER not in logged and VOTER not in logged


async def test_a_failed_poll_cleanup_is_logged_and_startup_goes_on(db: Database, caplog: pytest.LogCaptureFixture,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.INFO)

    def broken(conn: Any) -> list[int]:
        raise RuntimeError("disk trouble")

    monkeypatch.setattr(bindings, "clear_unbound_open_polls", broken)

    await panel_main.clear_unbound_polls(db)          # must not raise

    assert "poll_unbound_clear_failed" in [r.getMessage() for r in caplog.records]


async def test_the_session_cleanup_and_the_poll_cleanup_both_run_at_startup(db: Database,
                                                                            caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    await db.run(lambda c: _store(c, _card(c, "alpha")))

    await panel_main.clear_unbound_sessions(db)
    await panel_main.clear_unbound_polls(db)

    assert "poll_unbound_cleared" in [r.getMessage() for r in caplog.records]
