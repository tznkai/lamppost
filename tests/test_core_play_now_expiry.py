# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Play-now expiry as a core use case, run through the fake chat and a real database. These pin the decisions the
adapter relies on: which rows expire, the compare-and-set that expires each row once, the expired view with the counted
number, the card lock held around the expiry, and the reaction hook that runs after the lock is released. The file
imports nothing from `lamppost_fluxer` or `fluxer_client`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from tests.binding_util import add_play_now
from lamppost.domain import cards, play_now
from lamppost.domain.locks import CardLocks
from lamppost.domain.play_now import PlayNow
from lamppost.ports import ActorRef, PlaceRef, SurfaceRef
from lamppost.usecases import play_now as uc_play_now
from lamppost.views import PlayNowCall
from tests.dbutil import open_test_db
from tests.fake_chat import FakeChatAdapter

GUILD = "2001"
CHANNEL = "1001"
PRESSER = "3001"
ADMIN = "3009"
NOW = 1_900_000_000


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def _card(tmp_path: Path, name: str) -> tuple:
    db = open_test_db(tmp_path / name)

    def make(conn) -> int:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        return card_id

    card_id = await db.run(make)
    return db, card_id


async def _add_call(db, card_id: int, *, expires_at: int, message: str = "9001") -> int:
    return await db.run(lambda c: add_play_now(
        c, card_id=card_id, guild_id=GUILD, channel_id=CHANNEL, message_id=message, presser_id=PRESSER,
        offers_wake=False, now=NOW - 3600, expires_at=expires_at))


def _deps(db, chat: FakeChatAdapter, locks: CardLocks, *, count: int | None = 4, clock: Clock | None = None,
          cleared: list | None = None, targets: list | None = None) -> uc_play_now.PlayNowEndDeps:
    async def count_playing(_row: PlayNow) -> int | None:
        return count

    async def targets_locked(rows) -> list:
        return list(targets or [])

    async def clear_after_lock(found: list) -> None:
        if cleared is not None:
            cleared.append(found)

    return uc_play_now.PlayNowEndDeps(db=db, clock=clock or Clock(NOW), chat=chat, locks=locks,
                                      count_playing=count_playing, targets_locked=targets_locked,
                                      clear_after_lock=clear_after_lock)


async def test_a_due_call_expires_and_its_update_carries_the_counted_playing_number(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_counted.db")
    row_id = await _add_call(db, card_id, expires_at=NOW - 1)
    chat = FakeChatAdapter()
    await uc_play_now.expire_play_now(_deps(db, chat, CardLocks(), count=4))
    assert await db.run(lambda c: play_now.get_by_id(c, row_id)) is not None
    assert (await db.run(lambda c: play_now.get_by_id(c, row_id))).state == "expired"
    updates = chat.updates_for(SurfaceRef("play_now", card_id, None))
    assert len(updates) == 1
    view = updates[0]
    assert isinstance(view, PlayNowCall)
    assert view.state == "expired"
    assert view.playing_count == 4
    assert view.play_now_id == row_id
    assert view.mention_role is None
    assert view.presser == ActorRef("fake", PRESSER)
    assert view.target == PlaceRef("fake", CHANNEL)
    assert view.community == PlaceRef("fake", GUILD)


async def test_a_call_whose_count_cannot_be_read_expires_with_no_number(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_no_count.db")
    await _add_call(db, card_id, expires_at=NOW - 1)
    chat = FakeChatAdapter()
    await uc_play_now.expire_play_now(_deps(db, chat, CardLocks(), count=None))
    (view,) = chat.updates_for(SurfaceRef("play_now", card_id, None))
    assert view.state == "expired" and view.playing_count is None


async def test_a_call_that_is_not_due_yet_is_left_live(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_not_due.db")
    row_id = await _add_call(db, card_id, expires_at=NOW + 60)
    chat = FakeChatAdapter()
    await uc_play_now.expire_play_now(_deps(db, chat, CardLocks()))
    assert chat.updates_for(SurfaceRef("play_now", card_id, None)) == []
    assert (await db.run(lambda c: play_now.get_by_id(c, row_id))).state == "live"


async def test_an_already_expired_call_is_not_updated_twice(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_twice.db")
    await _add_call(db, card_id, expires_at=NOW - 1)
    chat = FakeChatAdapter()
    deps = _deps(db, chat, CardLocks())
    await uc_play_now.expire_play_now(deps)
    await uc_play_now.expire_play_now(deps)
    assert len(chat.updates_for(SurfaceRef("play_now", card_id, None))) == 1


async def test_ending_a_stale_live_row_after_it_expired_updates_nothing(tmp_path: Path) -> None:
    """A caller that read the row live, then lost the race, must not edit the message again: the compare-and-set in
    `expire_if` is the only writer that decides."""
    db, card_id = await _card(tmp_path, "end_stale.db")
    row_id = await _add_call(db, card_id, expires_at=NOW + 3600)
    stale = await db.run(lambda c: play_now.get_by_id(c, row_id))
    await db.run(lambda c: play_now.expire_if(c, row_id))
    chat = FakeChatAdapter()
    ended = await uc_play_now.end_play_now_locked(_deps(db, chat, CardLocks()), [stale], {row_id: 2})
    assert ended == []
    assert chat.updates_for(SurfaceRef("play_now", card_id, None)) == []


async def test_expiry_holds_the_card_lock_around_the_update(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_lock.db")
    await _add_call(db, card_id, expires_at=NOW - 1)
    chat = FakeChatAdapter()
    locks = CardLocks()
    deps = _deps(db, chat, locks)
    async with locks.get(card_id):
        task = asyncio.ensure_future(uc_play_now.expire_play_now(deps))
        for _ in range(20):
            await asyncio.sleep(0)
        assert chat.updates_for(SurfaceRef("play_now", card_id, None)) == []
        assert not task.done()
    await task
    assert len(chat.updates_for(SurfaceRef("play_now", card_id, None))) == 1


async def test_reaction_targets_are_read_under_the_lock_and_cleared_after_it(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_clear.db")
    await _add_call(db, card_id, expires_at=NOW - 1)
    chat = FakeChatAdapter()
    locks = CardLocks()
    seen_locked: list[bool] = []
    cleared: list = []

    async def targets_locked(rows) -> list:
        seen_locked.append(locks.get(card_id).locked())
        return [("1001", "9001")]

    async def clear_after_lock(found: list) -> None:
        seen_locked.append(locks.get(card_id).locked())
        cleared.append(found)

    base = _deps(db, chat, locks)
    deps = uc_play_now.PlayNowEndDeps(db=base.db, clock=base.clock, chat=base.chat, locks=locks,
                                      count_playing=base.count_playing, targets_locked=targets_locked,
                                      clear_after_lock=clear_after_lock)
    await uc_play_now.expire_play_now(deps)
    assert seen_locked == [True, False]
    assert cleared == [[("1001", "9001")]]


async def test_a_count_that_raises_for_one_row_does_not_stop_the_next_due_row(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "expire_isolated.db")
    bad = await _add_call(db, card_id, expires_at=NOW - 1, message="9001")
    good = await _add_call(db, card_id, expires_at=NOW - 1, message="9002")
    chat = FakeChatAdapter()
    base = _deps(db, chat, CardLocks())

    async def count_playing(row: PlayNow) -> int | None:
        if row.id == bad:
            raise RuntimeError("count failed")
        return 4

    deps = uc_play_now.PlayNowEndDeps(db=db, clock=base.clock, chat=chat, locks=base.locks,
                                      count_playing=count_playing, targets_locked=base.targets_locked,
                                      clear_after_lock=base.clear_after_lock)
    await uc_play_now.expire_play_now(deps)
    assert (await db.run(lambda c: play_now.get_by_id(c, good))).state == "expired"
    updates = chat.updates_for(SurfaceRef("play_now", card_id, None))
    assert [view.play_now_id for view in updates] == [good]


async def test_an_update_that_raises_for_one_row_does_not_stop_the_other_rows_from_ending(tmp_path: Path) -> None:
    db, card_id = await _card(tmp_path, "end_isolated.db")
    first = await _add_call(db, card_id, expires_at=NOW - 1, message="9001")
    second = await _add_call(db, card_id, expires_at=NOW - 1, message="9002")
    rows = [await db.run(lambda c, row_id=row_id: play_now.get_by_id(c, row_id)) for row_id in (first, second)]
    chat = FakeChatAdapter()
    real_update = chat.update
    failed: list[bool] = []

    async def update_failing_first(surface: SurfaceRef, view: PlayNowCall) -> object:
        if not failed:
            failed.append(True)
            raise RuntimeError("update failed")
        return await real_update(surface, view)

    chat.update = update_failing_first
    ended = await uc_play_now.end_play_now_locked(_deps(db, chat, CardLocks()), rows,
                                                  {first: 2, second: 2})
    assert [pn.id for pn in ended] == [first, second]
    assert (await db.run(lambda c: play_now.get_by_id(c, second))).state == "expired"
    updates = chat.updates_for(SurfaceRef("play_now", card_id, None))
    assert [view.play_now_id for view in updates] == [second]
