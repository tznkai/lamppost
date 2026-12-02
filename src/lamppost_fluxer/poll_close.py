# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Closing a poll, as the Fluxer side calls it. The close itself (rank, compare-and-set close, the flush and the seeding of
the winner's reactions) is the core's and the poll post's; this class is the one place the adapter's callers reach it.

Every way of closing a poll goes through here: `!poll close` now, the timed job, `!card archive` and a deleted poll
message later. The ranking and the close share one transaction, so a vote or a command can never change a poll between
the ranking and its close."""

from __future__ import annotations

import time
from collections.abc import Callable

from lamppost.domain import polls
from lamppost.domain.locks import CardLocks
from lamppost.store.db import Database
from lamppost.usecases import polls as uc
from lamppost_fluxer.poll_deps import make_deps
from lamppost_fluxer.poll_post import PollPost

Closed = uc.Closed   # re-exported: the outcome of a committed close


class PollCloser:
    def __init__(self, *, db: Database, locks: CardLocks, poll_post: PollPost,
                 clock: Callable[[], float] = time.time) -> None:
        self._poll_post = poll_post
        self.deps = make_deps(db=db, locks=locks, chat=poll_post, clock=clock)

    async def close(self, poll_id: int, *, outcome_override: str | None = None) -> uc.Closed | None:
        """Take the card lock, close, release, then flush and seed. None when the poll was not open."""
        return await uc.close_poll(self.deps, poll_id=poll_id, outcome_override=outcome_override)

    async def close_locked(self, poll_id: int, *, outcome_override: str | None = None) -> uc.Closed | None:
        """As close(), for a caller that already holds this poll's card lock (it edits under that lock)."""
        return await uc.close_poll_locked(self.deps, poll_id=poll_id, outcome_override=outcome_override)

    async def on_message_gone(self, poll_id: int) -> None:
        """The poll message answered 404 to an edit. An open poll closes as removed; a closed one is left. The read is
        made without the card lock: when the 404 comes from an archive's own flush, the archive holds the lock and has
        already closed the poll, so this returns before it would take the lock again."""
        poll = await self.deps.db.run(lambda c: polls.get(c, poll_id))
        if poll is None or poll.state != "open":
            return
        await self.close(poll_id, outcome_override="removed")
