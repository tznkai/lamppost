# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer message bindings against a real SQLite file: where a card, a copy or the board is posted, and the
compare-and-set writes that a MESSAGE_DELETE can race. These cases moved here from the core store tests."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from lamppost.domain import cards, polls, sessions, subscriptions
from lamppost.ports import SurfaceRef
from lamppost.store.db import Database
from lamppost_fluxer import bindings
from tests.dbutil import open_test_db

GUILD = "4001"
CHANNEL = "3001"
OTHER_CHANNEL = "3002"
MESSAGE = "5001"
LATER_MESSAGE = "5002"
HASH = "a" * 64
LATER_HASH = "b" * 64


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = open_test_db(tmp_path / "panel.db")
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
async def card_id(db: Database) -> int:
    return await db.run(lambda c: cards.create_card(c, slug="alpha", title="Alpha", author_id="1001", now=1))


async def _sub(db: Database, card_id: int, channel_id: str = OTHER_CHANNEL) -> int:
    return await db.run(lambda c: subscriptions.add(c, card_id, GUILD, channel_id))


# Card messages -----------------------------------------------------------------------------------------

async def test_a_card_without_a_message_has_no_binding(db: Database, card_id: int) -> None:
    assert await db.run(lambda c: bindings.card_message(c, card_id)) is None


async def test_set_card_message_stores_the_channel_the_message_and_the_hash(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    found = await db.run(lambda c: bindings.card_message(c, card_id))
    assert found == bindings.CardMessage(CHANNEL, MESSAGE, HASH)


async def test_set_card_message_replaces_the_previous_message(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    await db.run(lambda c: bindings.set_card_message(c, card_id, OTHER_CHANNEL, LATER_MESSAGE, None))

    assert await db.run(lambda c: bindings.card_message(c, card_id)) == bindings.CardMessage(
        OTHER_CHANNEL, LATER_MESSAGE, None)


async def test_set_card_hash_if_stores_the_hash_only_for_the_message_the_card_holds(db: Database,
                                                                                  card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, None))

    assert await db.run(lambda c: bindings.set_card_hash_if(c, card_id, CHANNEL, MESSAGE, HASH)) is True
    assert await db.run(lambda c: bindings.set_card_hash_if(c, card_id, CHANNEL, LATER_MESSAGE, LATER_HASH)) is False
    assert await db.run(lambda c: bindings.set_card_hash_if(c, card_id, OTHER_CHANNEL, MESSAGE, LATER_HASH)) is False
    assert await db.run(lambda c: bindings.card_message(c, card_id)) == bindings.CardMessage(CHANNEL, MESSAGE, HASH)


async def test_clear_card_message_if_forgets_only_the_message_it_names(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.clear_card_message_if(c, CHANNEL, LATER_MESSAGE)) is None
    assert await db.run(lambda c: bindings.clear_card_message_if(c, CHANNEL, MESSAGE)) == card_id
    assert await db.run(lambda c: bindings.card_message(c, card_id)) is None


async def test_forget_card_message_clears_any_message(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    await db.run(lambda c: bindings.forget_card_message(c, card_id))

    assert await db.run(lambda c: bindings.card_message(c, card_id)) is None


async def test_deleting_the_card_deletes_its_binding(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    await db.run(lambda c: c.execute("DELETE FROM cards WHERE id = ?", (card_id,)))

    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM fluxer_card_message").fetchone()[0]) == 0


async def test_surface_for_a_card_message_names_the_card(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) == SurfaceRef("server", card_id)


# Copy messages -----------------------------------------------------------------------------------------

async def test_set_copy_message_stores_the_message_and_hash_of_one_copy(db: Database, card_id: int) -> None:
    sub_id = await _sub(db, card_id)

    await db.run(lambda c: bindings.set_copy_message(c, sub_id, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.copy_message(c, sub_id)) == bindings.CopyMessage(MESSAGE, HASH)


async def test_set_copy_hash_if_stores_the_hash_only_for_the_message_the_copy_holds(db: Database,
                                                                                  card_id: int) -> None:
    sub_id = await _sub(db, card_id)
    await db.run(lambda c: bindings.set_copy_message(c, sub_id, MESSAGE, None))

    assert await db.run(lambda c: bindings.set_copy_hash_if(c, sub_id, MESSAGE, HASH)) is True
    assert await db.run(lambda c: bindings.set_copy_hash_if(c, sub_id, LATER_MESSAGE, LATER_HASH)) is False
    assert await db.run(lambda c: bindings.copy_message(c, sub_id)) == bindings.CopyMessage(MESSAGE, HASH)


async def test_clear_copy_message_if_returns_the_card_only_for_the_message_it_names(db: Database,
                                                                                  card_id: int) -> None:
    sub_id = await _sub(db, card_id)
    await db.run(lambda c: bindings.set_copy_message(c, sub_id, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.clear_copy_message_if(c, OTHER_CHANNEL, LATER_MESSAGE)) is None
    assert await db.run(lambda c: bindings.clear_copy_message_if(c, OTHER_CHANNEL, MESSAGE)) == card_id
    assert await db.run(lambda c: bindings.copy_message(c, sub_id)) is None


async def test_clear_copy_messages_forgets_every_copy_and_keeps_the_subscriptions(db: Database,
                                                                                  card_id: int) -> None:
    first = await _sub(db, card_id, CHANNEL)
    second = await _sub(db, card_id, OTHER_CHANNEL)
    await db.run(lambda c: bindings.set_copy_message(c, first, MESSAGE, HASH))
    await db.run(lambda c: bindings.set_copy_message(c, second, LATER_MESSAGE, HASH))

    await db.run(lambda c: bindings.clear_copy_messages(c, card_id))

    assert await db.run(lambda c: bindings.copy_message(c, first)) is None
    assert await db.run(lambda c: bindings.copy_message(c, second)) is None
    assert len(await db.run(lambda c: subscriptions.list_for_card(c, card_id))) == 2


async def test_removing_a_subscription_deletes_its_copy_binding(db: Database, card_id: int) -> None:
    sub_id = await _sub(db, card_id)
    await db.run(lambda c: bindings.set_copy_message(c, sub_id, MESSAGE, HASH))

    await db.run(lambda c: subscriptions.remove_by_id(c, sub_id))

    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM fluxer_copy_message").fetchone()[0]) == 0


async def test_surface_for_a_copy_message_names_the_subscription(db: Database, card_id: int) -> None:
    sub_id = await _sub(db, card_id)
    await db.run(lambda c: bindings.set_copy_message(c, sub_id, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) == SurfaceRef("copy", sub_id)


# Board message -----------------------------------------------------------------------------------------

async def test_a_fresh_board_has_no_binding(db: Database) -> None:
    assert await db.run(bindings.board_message) is None


async def test_set_board_message_replaces_a_previous_message_and_its_channel(db: Database) -> None:
    await db.run(lambda c: bindings.set_board_message(c, CHANNEL, MESSAGE, HASH))

    await db.run(lambda c: bindings.set_board_message(c, OTHER_CHANNEL, LATER_MESSAGE, LATER_HASH))

    assert await db.run(bindings.board_message) == bindings.BoardMessage(OTHER_CHANNEL, LATER_MESSAGE, LATER_HASH)


async def test_clear_board_message_if_clears_only_the_message_it_names(db: Database) -> None:
    await db.run(lambda c: bindings.set_board_message(c, CHANNEL, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.clear_board_message_if(c, CHANNEL, LATER_MESSAGE)) is False
    assert await db.run(lambda c: bindings.clear_board_message_if(c, OTHER_CHANNEL, MESSAGE)) is False
    assert await db.run(bindings.board_message) == bindings.BoardMessage(CHANNEL, MESSAGE, HASH)

    assert await db.run(lambda c: bindings.clear_board_message_if(c, CHANNEL, MESSAGE)) is True
    assert await db.run(bindings.board_message) is None


async def test_set_board_hash_if_writes_only_while_the_board_still_holds_that_message(db: Database) -> None:
    await db.run(lambda c: bindings.set_board_message(c, CHANNEL, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.set_board_hash_if(c, CHANNEL, MESSAGE, LATER_HASH)) is True
    assert await db.run(lambda c: bindings.set_board_hash_if(c, CHANNEL, LATER_MESSAGE, HASH)) is False
    assert await db.run(lambda c: bindings.set_board_hash_if(c, OTHER_CHANNEL, MESSAGE, HASH)) is False
    assert await db.run(bindings.board_message) == bindings.BoardMessage(CHANNEL, MESSAGE, LATER_HASH)


async def test_surface_for_the_board_message_is_the_board(db: Database) -> None:
    await db.run(lambda c: bindings.set_board_message(c, CHANNEL, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) == SurfaceRef("board", 1)


async def test_an_unknown_message_is_no_surface(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    assert await db.run(lambda c: bindings.surface_for_message(c, LATER_MESSAGE)) is None


async def test_card_for_message_finds_the_card_holding_that_message(db: Database, card_id: int) -> None:
    await db.run(lambda c: bindings.set_card_message(c, card_id, CHANNEL, MESSAGE, HASH))

    found = await db.run(lambda c: bindings.card_for_message(c, MESSAGE))

    assert found is not None and found.id == card_id
    assert await db.run(lambda c: bindings.card_for_message(c, LATER_MESSAGE)) is None


async def test_subscription_for_message_finds_the_copy_holding_that_message(db: Database, card_id: int) -> None:
    sub_id = await _sub(db, card_id)
    await db.run(lambda c: bindings.set_copy_message(c, sub_id, MESSAGE, HASH))

    found = await db.run(lambda c: bindings.subscription_for_message(c, MESSAGE))

    assert found is not None and found.id == sub_id and found.card_id == card_id
    assert await db.run(lambda c: bindings.subscription_for_message(c, LATER_MESSAGE)) is None


# Session messages ---------------------------------------------------------------------------------------------

async def _session(db: Database, card_id: int) -> int:
    return await db.run(lambda c: sessions.add(c, card_id=card_id, guild_id=GUILD, channel_id=CHANNEL,
                                               starts_at=100, ends_at=200, proposer_id="1001", now=1))


async def test_a_new_session_has_no_message_until_it_is_bound(db: Database, card_id: int) -> None:
    session_id = await _session(db, card_id)

    assert await db.run(lambda c: bindings.session_message(c, session_id)) is None
    assert await db.run(lambda c: bindings.session_for_message(c, MESSAGE)) is None


async def test_set_session_message_binds_the_message_both_ways(db: Database, card_id: int) -> None:
    session_id = await _session(db, card_id)

    await db.run(lambda c: bindings.set_session_message(c, session_id, MESSAGE))

    assert await db.run(lambda c: bindings.session_message(c, session_id)) == MESSAGE
    assert await db.run(lambda c: bindings.session_for_message(c, MESSAGE)) == session_id


async def test_surface_for_a_session_message_names_the_session(db: Database, card_id: int) -> None:
    session_id = await _session(db, card_id)
    await db.run(lambda c: bindings.set_session_message(c, session_id, MESSAGE))

    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) == SurfaceRef("session", session_id)


async def test_clear_session_message_if_leaves_the_row_for_a_different_message(db: Database, card_id: int) -> None:
    session_id = await _session(db, card_id)
    await db.run(lambda c: bindings.set_session_message(c, session_id, MESSAGE))

    assert await db.run(lambda c: bindings.clear_session_message_if(c, session_id, LATER_MESSAGE)) is False
    assert await db.run(lambda c: bindings.session_message(c, session_id)) == MESSAGE


async def test_clear_session_message_if_removes_the_row_for_the_same_message(db: Database, card_id: int) -> None:
    session_id = await _session(db, card_id)
    await db.run(lambda c: bindings.set_session_message(c, session_id, MESSAGE))

    assert await db.run(lambda c: bindings.clear_session_message_if(c, session_id, MESSAGE)) is True
    assert await db.run(lambda c: bindings.session_message(c, session_id)) is None
    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) is None


async def test_deleting_a_session_deletes_its_binding(db: Database, card_id: int) -> None:
    session_id = await _session(db, card_id)
    await db.run(lambda c: bindings.set_session_message(c, session_id, MESSAGE))

    await db.run(lambda c: sessions.delete(c, session_id))

    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM fluxer_session_message").fetchone()[0]) == 0


async def test_a_message_id_cannot_be_bound_to_two_sessions(db: Database, card_id: int) -> None:
    first = await _session(db, card_id)
    second = await _session(db, card_id)
    await db.run(lambda c: bindings.set_session_message(c, first, MESSAGE))

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        await db.run(lambda c: bindings.set_session_message(c, second, MESSAGE))
    assert await db.run(lambda c: bindings.session_message(c, second)) is None


# Poll messages and ballot DMs ---------------------------------------------------------------------------------

BALLOT_DM_CHANNEL = "3006"
BALLOT_DM = "5010"


async def _poll(db: Database, card_id: int, *, parent: int | None = None, kind: str = "approval") -> int:
    """A poll on the card's home scope. A card has one open poll per scope, so a second poll needs its own card."""
    poll_id = await db.run(lambda c: polls.create(c, card_id=card_id, guild_id=GUILD, channel_id=CHANNEL,
                                                  starter_id="1001", kind=kind, parent_poll_id=parent, now=1,
                                                  closes_at=100, ballot_size=3, options=[(200, "offered")],
                                                  recipients=["1002", "1003"]))
    assert poll_id is not None
    return poll_id


async def _other_card(db: Database, slug: str) -> int:
    return await db.run(lambda c: cards.create_card(c, slug=slug, title=slug.title(), author_id="1001", now=1))


async def test_a_new_poll_has_no_message_until_it_is_bound(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)

    assert await db.run(lambda c: bindings.poll_message(c, poll_id)) is None
    assert await db.run(lambda c: bindings.poll_for_message(c, MESSAGE)) is None


async def test_set_poll_message_binds_the_message_both_ways(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)

    await db.run(lambda c: bindings.set_poll_message(c, poll_id, MESSAGE))

    assert await db.run(lambda c: bindings.poll_message(c, poll_id)) == MESSAGE
    assert await db.run(lambda c: bindings.poll_for_message(c, MESSAGE)) == poll_id


async def test_surface_for_a_poll_message_names_the_poll(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)
    await db.run(lambda c: bindings.set_poll_message(c, poll_id, MESSAGE))

    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) == SurfaceRef("poll", poll_id)


async def test_a_message_id_cannot_be_bound_to_two_polls(db: Database, card_id: int) -> None:
    first = await _poll(db, card_id)
    second = await _poll(db, await _other_card(db, "beta"))
    await db.run(lambda c: bindings.set_poll_message(c, first, MESSAGE))

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        await db.run(lambda c: bindings.set_poll_message(c, second, MESSAGE))
    assert await db.run(lambda c: bindings.poll_message(c, second)) is None


async def test_clear_poll_message_if_clears_only_the_message_it_names(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)
    await db.run(lambda c: bindings.set_poll_message(c, poll_id, MESSAGE))

    assert await db.run(lambda c: bindings.clear_poll_message_if(c, poll_id, LATER_MESSAGE)) is False
    assert await db.run(lambda c: bindings.poll_message(c, poll_id)) == MESSAGE
    assert await db.run(lambda c: bindings.clear_poll_message_if(c, poll_id, MESSAGE)) is True
    assert await db.run(lambda c: bindings.poll_message(c, poll_id)) is None
    assert await db.run(lambda c: bindings.surface_for_message(c, MESSAGE)) is None


async def test_deleting_a_poll_deletes_its_bindings(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)
    await db.run(lambda c: bindings.set_poll_message(c, poll_id, MESSAGE))
    await db.run(lambda c: bindings.set_ballot_message(c, poll_id, "1002", channel_id=BALLOT_DM_CHANNEL,
                                                       message_id=BALLOT_DM))

    assert await db.run(lambda c: polls.delete_open(c, poll_id)) is True

    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM fluxer_poll_message").fetchone()[0]) == 0
    assert await db.run(lambda c: c.execute("SELECT COUNT(*) FROM fluxer_ballot_message").fetchone()[0]) == 0


async def test_a_ballot_dm_is_bound_per_ballot_and_read_back(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)

    await db.run(lambda c: bindings.set_ballot_message(c, poll_id, "1002", channel_id=BALLOT_DM_CHANNEL,
                                                       message_id=BALLOT_DM))

    assert await db.run(lambda c: bindings.ballot_message(c, poll_id, "1002")) == bindings.BallotMessage(
        BALLOT_DM_CHANNEL, BALLOT_DM)
    assert await db.run(lambda c: bindings.ballot_message(c, poll_id, "1003")) is None
    assert await db.run(lambda c: bindings.ballot_messages(c, poll_id)) == {
        "1002": bindings.BallotMessage(BALLOT_DM_CHANNEL, BALLOT_DM)}


async def test_a_ballot_dm_binding_needs_its_ballot(db: Database, card_id: int) -> None:
    poll_id = await _poll(db, card_id)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        await db.run(lambda c: bindings.set_ballot_message(c, poll_id, "1009", channel_id=BALLOT_DM_CHANNEL,
                                                           message_id=BALLOT_DM))


async def test_clear_unbound_open_polls_removes_only_the_open_polls_with_no_message(db: Database,
                                                                                   card_id: int) -> None:
    bound = await _poll(db, card_id)
    await db.run(lambda c: bindings.set_poll_message(c, bound, MESSAGE))
    unbound = await _poll(db, await _other_card(db, "beta"))
    closed_unbound = await _poll(db, await _other_card(db, "gamma"))
    await db.run(lambda c: polls.close_if_open(c, closed_unbound, now=2, outcome="none", winner_option_id=None))

    removed = await db.run(lambda c: bindings.clear_unbound_open_polls(c))

    assert removed == [unbound]
    assert await db.run(lambda c: polls.get(c, bound)) is not None
    assert await db.run(lambda c: polls.get(c, closed_unbound)) is not None
    assert await db.run(lambda c: polls.get(c, unbound)) is None
