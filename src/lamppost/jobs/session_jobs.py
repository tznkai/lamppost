# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The timed session work, run on every poller tick: a session ends at its end time, a weekly series posts its next
occurrence one day after the current start, and an asleep heads-up goes to the admins in the 30 minutes before a session
with people going.

Each job lists what is due without a lock, then acts on each item under the card's lock. Every state change is one
transaction that reads the session again, so a move, a cancel or a repeat change made since the listing is respected, and
a write refuses when the row has changed. Only the show of a new occurrence runs under the lock; edits and notices run
after it. `due` is the soonest time anything is still to happen, so the poller's wait ends there and never passes it.

A weekly occurrence is stored before it is shown. A failed show removes the stored row and clears the predecessor's
mark, so the next tick retries it. Known limitation (AC5.4): a weekly occurrence is stored at most once, but its message
is not guaranteed to be posted once. If a send reaches Fluxer and its response is lost, or the process dies between the
send and the bind, the next tick posts a second visible message for the same occurrence. Only one row is ever stored for
it, and the first message has no binding, so the bot never edits or deletes it. AC5.4 is a guarantee about stored rows,
not about messages a member can see.

The chat-specific follow-up for a session that was shown or ended (the reaction seeds, the footer edit, the mirrors and a
poller kick) runs through the `shown` hook, after the lock is released.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from lamppost.domain import cards, scope, session_time, sessions, subscriptions
from lamppost.domain.cards import Card
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.domain.sessions import Session
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Notice, ShowOutcome, SurfaceRef
from lamppost.usecases.sessions import Deps, view_by_id

log = logging.getLogger(__name__)

# (step, session id): called after the step has ended or shown that session, and after the card lock is released.
# `step` is "end" or "recur". A raising hook is logged as session_job_hook_failed, and the step's other sessions
# still run.
ShownHook = Callable[[str, int], Awaitable[None]]


class _AlreadyPosted(Exception):
    """The occurrence's successor was already marked posted, so a second writer got there first: the store is refused."""


@dataclass(frozen=True)
class _Plan:
    """A due occurrence as read under the card's lock. `stop` means the card is full: the series ends, and the proposer
    is told once after the lock is released."""
    session: Session
    card: Card
    starts: int
    ends: int
    stop: bool


@dataclass(frozen=True)
class _Alert:
    """A heads-up that the transaction has marked sent, with the values its notices need."""
    going: int
    session_id: int
    card_id: int


def _end_tx(conn: Any, session_id: int, now: int) -> bool:
    """Ends the session when it is still upcoming and its end has passed, as read in this transaction: a move made since
    the listing may have pushed the end into the future."""
    session = sessions.get(conn, session_id)
    if session is None or session.state != "upcoming" or session.ends_at > now:
        return False
    return sessions.end_if(conn, session_id, now)


def _plan_tx(conn: Any, session_id: int, now: int, zone: ZoneInfo) -> _Plan | None:
    """Reads the occurrence again and works out its successor. A series whose card is no longer live, or whose copy is
    gone or no longer local or both, is cleared and skipped. A paused copy's series is skipped and kept, so it waits for
    a resume. A full card clears the whole series and returns a stop plan, so the proposer gets one note."""
    session = sessions.get(conn, session_id)
    if session is None or session.recurrence != "weekly" or session.next_posted:
        return None
    if session.starts_at + sessions.RECURRENCE_LEAD > now:
        return None   # moved since it was listed, so no longer due
    card = cards.get_by_id(conn, session.card_id)
    if card is None or card.state != "live":
        cleared = sessions.set_series_recurrence(conn, session.series_id, None)
        log_event(log, "session_series_cleared", session_id=session.id, card_id=session.card_id, count=cleared,
                  reason="card_not_live")
        return None
    if session.scope_sub_id is not None:
        sub = subscriptions.get_by_id(conn, session.scope_sub_id)
        if sub is None or not sub.is_scope:   # the copy is gone, or is no longer local or both: the series ends
            cleared = sessions.set_series_recurrence(conn, session.series_id, None)
            log_event(log, "session_series_cleared", session_id=session.id, card_id=session.card_id,
                      sub_id=session.scope_sub_id, count=cleared, reason="scope_gone")
            return None
    if scope.scope_of(conn, card, session.scope_sub_id) is None:
        return None                           # a paused copy: its series waits here until it is resumed
    start = session_time.next_weekly(datetime.fromtimestamp(session.starts_at, zone), tz=zone,
                                     now=datetime.fromtimestamp(now, zone))
    starts = int(start.timestamp())
    ends = starts + (session.ends_at - session.starts_at)
    try:
        sessions.check_caps(conn, session.card_id, None, scope_sub_id=session.scope_sub_id)
    except sessions.SessionCapReached:
        sessions.set_series_recurrence(conn, session.series_id, None)
        return _Plan(session, card, starts, ends, stop=True)
    return _Plan(session, card, starts, ends, stop=False)


def _store_tx(conn: Any, plan: _Plan, now: int) -> int:
    """Marks the occurrence's successor posted and stores the successor, in one transaction, before it is shown. A refused
    mark or a failed insert rolls both back, and nothing is posted."""
    session = plan.session
    if not sessions.mark_next_posted_if(conn, session.id):
        raise _AlreadyPosted
    return sessions.add(conn, card_id=session.card_id, guild_id=session.guild_id, channel_id=session.channel_id,
                        starts_at=plan.starts, ends_at=plan.ends, proposer_id=session.proposer_id, now=now,
                        location_text=session.location_text, seats=session.seats, recurrence="weekly",
                        series_id=session.series_id, proposer_cap=False, scope_sub_id=session.scope_sub_id)


def _undo_tx(conn: Any, *, predecessor_id: int, stored_id: int) -> None:
    """Removes a stored successor whose show failed, and clears the predecessor's mark, so the next tick retries it."""
    sessions.delete(conn, stored_id)
    sessions.unmark_next_posted(conn, predecessor_id)


def _headsup_tx(conn: Any, session_id: int, now: int) -> _Alert | None:
    """Checks the heads-up conditions as they are now and marks the heads-up sent in the same transaction. The card needs
    a manager, and someone must be going. A move clears the mark, so a moved session gets its own heads-up."""
    session = sessions.get(conn, session_id)
    if session is None or session.state != "upcoming" or session.headsup_sent:
        return None
    if not session.starts_at - sessions.HEADSUP_WINDOW <= now < session.starts_at:
        return None
    card = cards.get_by_id(conn, session.card_id)
    if card is None or card.manager is None:
        return None
    going = sessions.counts_of(conn, session.id).going
    if going == 0:
        return None
    if not sessions.mark_headsup_if(conn, session.id):
        return None
    return _Alert(going, session.id, session.card_id)


class SessionJobs:
    """The session jobs of the core. The chat side comes in through `deps.chat` (show, update and notify), so the same
    jobs run against the Fluxer adapter or the fake adapter in the tests."""

    def __init__(self, *, deps: Deps, zone: ZoneInfo, status_of: Callable[[int], CardStatus | None],
                 extra_due: Callable[[], float | None] = lambda: None, shown: ShownHook | None = None) -> None:
        self._deps = deps
        self._zone = zone
        self._status_of = status_of
        self._extra_due = extra_due     # the adapter's own timed work, such as a draft expiry
        self._shown = shown
        self.due: float | None = None   # the soonest time anything is still to happen: the poller's wait ends there

    async def run(self, *, headsup: bool = True) -> None:
        """One pass of every job. A failing job is logged and never stops the others or the poller. The heads-up reads the
        poller's cached statuses, so the poller passes `headsup=False` on a tick whose card pass did not finish. The
        heads-up then stays pending, and the next tick that does finish sends it. Then `due` is read either way."""
        steps: list[tuple[str, Callable[[], Awaitable[None]]]] = [("end", self._end), ("recur", self._recur)]
        if headsup:
            steps.append(("headsup", self._headsup))
        for kind, step in steps:
            try:
                await step()
            except Exception as exc:  # noqa: BLE001 - one failed job never stops the others or the poller
                log_event(log, "session_job_failed", level=logging.WARNING, kind=kind, reason=type(exc).__name__)
        try:
            self.due = await self._next_due()
        except Exception as exc:  # noqa: BLE001 - no wake-up is kept when none can be read: the poll interval still runs
            self.due = None
            log_event(log, "session_job_failed", level=logging.WARNING, kind="due", reason=type(exc).__name__)

    async def _after(self, step: str, session_id: int) -> None:
        """Runs the hook for one session. A raising hook is logged by its session id and exception type, and the step
        goes on to its next session."""
        if self._shown is None:
            return
        try:
            await self._shown(step, session_id)
        except Exception as exc:  # noqa: BLE001 - one session's follow-up must not stop the step's other sessions
            log_event(log, "session_job_hook_failed", level=logging.WARNING, kind=step, session_id=session_id,
                      reason=type(exc).__name__)

    async def _end(self) -> None:
        deps = self._deps
        now = int(deps.clock())
        candidates = await deps.db.run(lambda c: sessions.due_to_end(c, now))
        for candidate in candidates:
            async with deps.locks.get(candidate.card_id):
                ended = await deps.db.run(partial(_end_tx, session_id=candidate.id, now=now))
            if not ended:
                continue
            view = await deps.db.run(partial(view_by_id, adapter=deps.chat.name, session_id=candidate.id))
            if view is not None:
                await deps.chat.update(SurfaceRef("session", candidate.id, candidate.scope_sub_id), view)
            log_event(log, "session_ended", session_id=candidate.id, card_id=candidate.card_id)
            await self._after("end", candidate.id)

    async def _recur(self) -> None:
        now = int(self._deps.clock())
        candidates = await self._deps.db.run(lambda c: sessions.recurrence_due(c, now))
        for candidate in candidates:
            async with self._deps.locks.get(candidate.card_id):
                outcome = await self._occurrence_locked(candidate.id)
            if isinstance(outcome, _Plan):
                await self._dm_stopped(outcome)
            elif outcome is not None:
                await self._after("recur", outcome)

    async def _occurrence_locked(self, session_id: int) -> int | _Plan | None:
        """Under the card's lock: stores the successor, then shows it, or stops the series when the card is full. Returns the
        stored successor's id when it was shown, the stop plan, or None when nothing was posted. Nothing here is decided
        from a read taken before the lock."""
        deps = self._deps
        now = int(deps.clock())
        plan = await deps.db.run(partial(_plan_tx, session_id=session_id, now=now, zone=self._zone))
        if plan is None:
            return None
        if plan.stop:
            log_event(log, "session_series_stopped", session_id=session_id, card_id=plan.session.card_id)
            return plan
        try:
            new_id = await deps.db.run(partial(_store_tx, plan=plan, now=now))
        except Exception as exc:  # noqa: BLE001 - nothing is stored or posted, and the next tick retries it
            log_event(log, "session_recur_failed", level=logging.WARNING, card_id=plan.session.card_id,
                      reason=type(exc).__name__)
            return None
        if await self._show_occurrence(plan, new_id):
            return new_id
        await deps.db.run(partial(_undo_tx, predecessor_id=plan.session.id, stored_id=new_id))
        log_event(log, "session_recur_failed", level=logging.WARNING, card_id=plan.session.card_id,
                  reason="show_failed")
        return None

    async def _show_occurrence(self, plan: _Plan, new_id: int) -> bool:
        """Shows the stored successor as a provisional session. True when the chat adapter shows and binds it."""
        deps = self._deps
        view = await deps.db.run(lambda c: view_by_id(c, deps.chat.name, new_id, provisional=True))
        if view is None:
            return False
        outcome = await deps.chat.show(SurfaceRef("session", new_id, plan.session.scope_sub_id), view)
        return outcome is ShowOutcome.OK

    async def _dm_stopped(self, plan: _Plan) -> None:
        """After the lock: the proposer's one note that the series has stopped."""
        proposer = ActorRef(self._deps.chat.name, plan.session.proposer_id)
        await self._deps.chat.notify(proposer, Notice("session_series_stopped", session_id=plan.session.id))

    async def _headsup(self) -> None:
        deps = self._deps
        now = int(deps.clock())
        candidates = await deps.db.run(lambda c: sessions.headsup_candidates(c, now))
        for candidate in candidates:
            alert = await self._headsup_one(candidate.id, candidate.card_id, now)
            if alert is None:
                continue
            notice = Notice("session_headsup", session_id=alert.session_id, card_id=alert.card_id,
                            counts={"going": alert.going})
            for admin in sorted(deps.admins, key=lambda actor: actor.id):   # id order, as the admin DMs always went
                await deps.chat.notify(admin, notice)
            log_event(log, "session_headsup", session_id=alert.session_id, card_id=alert.card_id, count=alert.going)

    async def _headsup_one(self, session_id: int, card_id: int, now: int) -> _Alert | None:
        """Under the card's lock: the server's status is read, then the heads-up is marked sent only when every condition
        holds. The notices go out after the lock, in the caller."""
        deps = self._deps
        async with deps.locks.get(card_id):
            status = self._status_of(card_id)
            if status is None or status.kind is not StatusKind.ASLEEP:
                return None
            return await deps.db.run(partial(_headsup_tx, session_id=session_id, now=now))

    async def _next_due(self) -> float | None:
        """The soonest time still to happen: a session end, a recurrence, a heads-up or the adapter's own timed work. Only
        times after the clock now count, so work that is due but still pending gives no wake-up, and the poller cannot
        spin on it."""
        deps = self._deps
        clock_now = deps.clock()
        now = int(clock_now)
        times = await deps.db.run(lambda c: sessions.next_times(c, now))
        expiry = self._extra_due()
        pending = [when for when in (*times, expiry) if when is not None and when > clock_now]
        return min(pending) if pending else None
