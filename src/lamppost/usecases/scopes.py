# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ending a subscription scope and archiving a card: the chat-neutral plan. The core decides the order, the outcome of
each step and the reason keys. The adapter's `chat.retire` deletes the messages, and `store` writes the bindings inside
the core's own transactions.

The caller holds the card's lock for every function here. A play-now post's chat marks are returned, not removed: the
caller clears them after the lock is released, so no reactor removal holds the lock.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lamppost.domain import cards, play_now, polls, subscriptions
from lamppost.domain.play_now import PlayNow
from lamppost.logs import log_event
from lamppost.ports import ActorRef, ShowOutcome, SurfaceRef
from lamppost.stats.samples import forget_server
from lamppost.store.db import Database
from lamppost.usecases import play_now as play_now_uc
from lamppost.usecases import polls as poll_uc
from lamppost.usecases import sessions as session_uc

log = logging.getLogger(__name__)


class RetireChat(Protocol):
    """The part of the chat port the plan calls. `retire` deletes one surface's messages and returns the outcome:
    GONE (deleted, or never stored), OK (every message of a mirror set is gone), FORBIDDEN (refused with a 403, so the
    message stays), or FAILED (any other failure)."""

    name: str

    async def retire(self, surface: SurfaceRef) -> ShowOutcome: ...


class ScopeStore(Protocol):
    """The adapter's binding writes, which the plan asks for inside its own transactions."""

    def card_channel(self, conn: sqlite3.Connection, card_id: int) -> str | None:
        """The channel the card's own message is in, or None when it is not posted."""
        ...

    def copy_posted(self, conn: sqlite3.Connection, sub_id: int) -> bool:
        """Whether the copy has a stored message. The archive skips a copy that has none: it is not deleted, forgotten or
        counted."""
        ...

    def forget_card(self, conn: sqlite3.Connection, card_id: int) -> None:
        """Forgets the card's message and every copy message, in the archive's state transaction."""
        ...

    def forget_copies(self, conn: sqlite3.Connection, sub_ids: Sequence[int]) -> None:
        """Forgets the copies that were deleted before a stopped archive, so the poller posts them again."""
        ...


@dataclass(frozen=True)
class ScopeDeps:
    """What the plan needs. `sessions`, `polls` and `play_now` are None when the caller has no such surface wired; the
    step is then skipped."""
    db: Database
    chat: RetireChat
    store: ScopeStore
    clock: Callable[[], float]
    sessions: session_uc.Deps | None = None
    polls: poll_uc.Deps | None = None
    play_now: play_now_uc.PlayNowEndDeps | None = None


@dataclass(frozen=True)
class ScopeEnded:
    sessions: int                       # cancelled
    poll_closed: bool
    play_now: tuple[PlayNow, ...]       # ended
    clears: tuple[Any, ...]             # the adapter's mark targets, cleared after the lock
    mirrors_left: tuple[str, ...]       # channels where a mirror delete failed


@dataclass(frozen=True)
class ArchiveResult:
    """`reason` is None when the card is archived. Otherwise it is "no_such_card", "already_archived" or "retry" (a
    copy or the card's own message failed to delete, so the card stays live). `left` names the channels that kept a
    message, in reply order. `copies_forgotten` lists the copies a stopped archive deleted and forgot."""
    reason: str | None
    left: tuple[str, ...] = ()
    clears: tuple[Any, ...] = ()
    copies_forgotten: tuple[int, ...] = ()


async def end_scope_locked(deps: ScopeDeps, *, card_id: int, sub_id: int, actor: ActorRef,
                           counts: Mapping[int, int]) -> ScopeEnded:
    """Ends everything the subscription scope owns, plus its mirrors: its upcoming sessions, its open poll (closed with
    no winner), its live play-now posts and its mirrors. `counts` maps the scope's live play-now ids to the reactor
    counts the caller read before the lock. The scope's rows are not deleted here."""
    cancelled = 0
    if deps.sessions is not None:
        cancelled = await session_uc.cancel_card_sessions_locked(deps.sessions, card_id=card_id, actor=actor,
                                                                scope=sub_id)
    poll_closed = await _close_scope_poll_locked(deps, card_id, sub_id)
    live = await deps.db.run(lambda c: play_now.live_for_scope(c, card_id, sub_id))
    ended, clears = await _end_play_now_locked(deps, live, counts)
    mirrors_left = await retire_mirrors_locked(deps, sub_id)
    log_event(log, "scope_ended", card_id=card_id, sub_id=sub_id, count=cancelled)
    return ScopeEnded(sessions=cancelled, poll_closed=poll_closed, play_now=tuple(ended),
                      clears=tuple(clears), mirrors_left=mirrors_left)


async def retire_mirrors_locked(deps: ScopeDeps, sub_id: int) -> tuple[str, ...]:
    """Retires every mirror of one copy with a single call. Returns the channel the copy's mirrors are posted to, the
    scope target (its local channel, else its own channel), when a mirror was left behind. The core cannot read the
    mirror rows, so it names that channel: every mirror of a copy is in its scope target, because a channel change
    deletes the mirrors before it stores the new local channel, and a redirect clears the local channel only after the
    end."""
    outcome = await deps.chat.retire(SurfaceRef("mirror", object_id=sub_id))
    if outcome in (ShowOutcome.OK, ShowOutcome.GONE):
        return ()
    sub = await deps.db.run(lambda c: subscriptions.get_by_id(c, sub_id))
    return () if sub is None else (sub.local_channel_id or sub.channel_id,)


async def archive_server_locked(deps: ScopeDeps, *, card_id: int, actor: ActorRef,
                                counts: Mapping[int, int]) -> ArchiveResult:
    """Archives a card, in this order: cancels every upcoming session of the card; closes every open poll with no winner
    (a failed close is logged and the archive goes on); expires every live play-now post; retires every copy's
    mirrors; retires every copy; retires the card's own message last; then changes the state to archived.

    A copy with no stored message is skipped: it is not deleted, forgotten or counted. A copy or the card's message that
    is refused (FORBIDDEN) stays in place, the archive goes on, and it is named in `left`. Any other failure (FAILED)
    stops the archive while the card stays live, and the copies already deleted are returned in `copies_forgotten` and
    forgotten."""
    current = await deps.db.run(lambda c: cards.get_by_id(c, card_id))
    if current is None:
        return ArchiveResult("no_such_card")
    if current.state == "archived":
        return ArchiveResult("already_archived")
    subs = await deps.db.run(lambda c: subscriptions.list_for_card(c, card_id))
    if deps.sessions is not None:
        await session_uc.cancel_card_sessions_locked(deps.sessions, card_id=card_id, actor=actor)
    await _close_open_polls_locked(deps, card_id)
    live = await deps.db.run(lambda c: play_now.live_for_card(c, card_id))
    ended, clears = await _end_play_now_locked(deps, live, counts)
    left: list[str] = []
    for sub in subs:
        left.extend(await retire_mirrors_locked(deps, sub.id))
    deleted: list[int] = []
    for sub in subs:
        if not await deps.db.run(lambda c, sub_id=sub.id: deps.store.copy_posted(c, sub_id)):
            continue
        outcome = await deps.chat.retire(SurfaceRef("copy", card_id, scope_sub_id=sub.id))
        if outcome is ShowOutcome.FAILED:
            return await _stopped(deps, deleted, clears)
        if outcome is ShowOutcome.FORBIDDEN:
            left.append(sub.channel_id)
        else:
            deleted.append(sub.id)
    home = await deps.db.run(lambda c: deps.store.card_channel(c, card_id))
    outcome = await deps.chat.retire(SurfaceRef("server", card_id))
    if outcome is ShowOutcome.FAILED:
        return await _stopped(deps, deleted, clears)
    if outcome is ShowOutcome.FORBIDDEN and home is not None:
        left.append(home)
    now = int(deps.clock())

    def archive_tx(conn: sqlite3.Connection) -> None:
        deps.store.forget_card(conn, card_id)
        forget_server(conn, card_id)   # its samples and buckets go; its grid stays
        cards.set_state(conn, card_id, "archived", now)

    await deps.db.run(archive_tx)
    return ArchiveResult(None, left=tuple(dict.fromkeys(left)), clears=tuple(clears))


async def _stopped(deps: ScopeDeps, deleted: list[int], clears: Sequence[Any]) -> ArchiveResult:
    """The archive stops with the card live. The copies it already deleted are forgotten, so the poller posts them again."""
    if deleted:
        await deps.db.run(lambda c: deps.store.forget_copies(c, deleted))
    return ArchiveResult("retry", clears=tuple(clears), copies_forgotten=tuple(deleted))


async def _end_play_now_locked(deps: ScopeDeps, live: Sequence[PlayNow],
                               counts: Mapping[int, int]) -> tuple[list[PlayNow], list[Any]]:
    """Expires the live rows and reads their mark targets. The targets are read before the caller deletes any mirror
    row. Returns (ended rows, mark targets)."""
    if deps.play_now is None or not live:
        return [], []
    ended = await play_now_uc.end_play_now_locked(deps.play_now, live, counts)
    if not ended:
        return [], []
    return ended, list(await deps.play_now.targets_locked(ended))


async def _close_scope_poll_locked(deps: ScopeDeps, card_id: int, sub_id: int) -> bool:
    """Closes the scope's open poll with no winner. A failure is logged and the scope's end goes on."""
    if deps.polls is None:
        return False
    poll = await deps.db.run(lambda c: polls.open_for_scope(c, card_id, sub_id))
    if poll is None:
        return False
    try:
        closed = await poll_uc.close_poll_locked(deps.polls, poll_id=poll.id, outcome_override="none")
    except Exception as exc:  # noqa: BLE001 - a poll that cannot close must not stop the scope's end
        log_event(log, "scope_poll_close_failed", level=logging.WARNING, card_id=card_id, sub_id=sub_id,
                  reason=type(exc).__name__)
        return False
    return closed is not None


async def _close_open_polls_locked(deps: ScopeDeps, card_id: int) -> None:
    """Closes every open poll of the card, in every scope, with no winner. A failed close is logged per poll and the
    archive goes on."""
    if deps.polls is None:
        return
    open_polls = await deps.db.run(lambda c: polls.open_for_card_any(c, card_id))
    for poll in open_polls:
        try:
            await poll_uc.close_poll_locked(deps.polls, poll_id=poll.id, outcome_override="none")
        except Exception as exc:  # noqa: BLE001 - a poll that cannot close must not stop the archive
            log_event(log, "poll_archive_failed", level=logging.WARNING, card_id=card_id, reason=type(exc).__name__)
