# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The session use cases: propose, RSVP, cancel, move, series, location, seats, and the card-wide cancel.

Every change is one compare-and-set transaction under the card's lock, and it reads the session again inside that
transaction, so nothing decided before the lock is trusted as current. The message edit and the DMs run after the
lock is released, except for `cancel_card_sessions_locked`, which the caller already holds the lock for. The chat port
gets a `SessionView` built from the stored state, and never a message id.
"""

from __future__ import annotations

import itertools
import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from lamppost.domain import cards, rsvp, sessions
from lamppost.domain.cards import Card
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.scope import Scope, scope_of
from lamppost.domain.sessions import Session
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Delivery, Done, Notice, Refused, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import SessionView

log = logging.getLogger(__name__)


class SessionSurfaces(Protocol):
    """The part of the chat port the session use cases call."""

    name: str

    async def show(self, surface: SurfaceRef, view: SessionView) -> ShowOutcome: ...

    async def update(self, surface: SurfaceRef, view: SessionView) -> ShowOutcome: ...

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery: ...


class AllScopes:
    """The type of ALL_SCOPES: every scope of a card, for the archive's cancel."""

    def __repr__(self) -> str:
        return "ALL_SCOPES"


ALL_SCOPES = AllScopes()


class Tickets:
    """One ticket per committed RSVP change. A change edits the message only while its ticket is the newest for its
    session, since the newest change's edit renders the latest state and covers the older ones."""

    def __init__(self) -> None:
        self._next = itertools.count(1)
        self._latest: dict[int, int] = {}

    def stamp(self, session_id: int) -> int:
        ticket = next(self._next)
        self._latest[session_id] = ticket
        return ticket

    def is_latest(self, session_id: int, ticket: int) -> bool:
        return self._latest.get(session_id) == ticket


@dataclass(frozen=True)
class SessionSettings:
    length_seconds: int


@dataclass(frozen=True)
class Holder:
    """A removal that the adapter found still held on another message of the session. The removal is ignored: the
    user's origin moves to `origin` (None is home), and nothing else changes."""
    origin: int | None


ChannelFor = Callable[[Card, Scope], str | None]


class RsvpOrigins(Protocol):
    """The adapter's record of the message an RSVP reaction was seen on. The core keeps only the mirror the reaction came
    through (`via_sub_id`). The adapter writes its origin in the same transaction, after each presence write."""

    def after_presence(self, conn: sqlite3.Connection, session_id: int, user_id: str, choice: str,
                       via_sub_id: int | None) -> None: ...

    def after_hold(self, conn: sqlite3.Connection, session_id: int, user_id: str) -> None: ...


class NoOrigins:
    """Records nothing. For a caller with no message to record, such as the core alone under test."""

    def after_presence(self, conn: sqlite3.Connection, session_id: int, user_id: str, choice: str,
                       via_sub_id: int | None) -> None:
        return None

    def after_hold(self, conn: sqlite3.Connection, session_id: int, user_id: str) -> None:
        return None


@dataclass(frozen=True)
class Deps:
    db: Database
    locks: CardLocks
    chat: SessionSurfaces
    admins: Admins
    clock: Callable[[], float]
    settings: SessionSettings
    channel_for: ChannelFor   # the channel a scope posts in, read without I/O; the adapter supplies it
    origins: RsvpOrigins
    tickets: Tickets = field(default_factory=Tickets)


def cancel_tx(conn: sqlite3.Connection, session_id: int, now: int) -> tuple[Session, Card] | None:
    """Cancels an upcoming session and returns it with its card, or None when it is not upcoming."""
    if not sessions.cancel_if(conn, session_id, now):
        return None
    return _read(conn, session_id)


def _read(conn: sqlite3.Connection, session_id: int) -> tuple[Session, Card] | None:
    session = sessions.get(conn, session_id)
    if session is None:
        return None
    card = cards.get_by_id(conn, session.card_id)
    if card is None:
        return None
    return session, card


def view_of(conn: sqlite3.Connection, adapter: str, session: Session, card: Card, *, scrubbed: bool = False,
            provisional: bool = False) -> SessionView:
    """The view of one stored session: its counts, and its going, waiting and maybe users in display order."""
    rsvps = sessions.rsvps_of(conn, session.id)

    def actors(users: Sequence[str]) -> tuple[ActorRef, ...]:
        return tuple(ActorRef(adapter, user_id) for user_id in users)

    going = sorted(user for user, (state, _) in rsvps.items() if state == "going")
    waiting = sorted((user for user, (state, _) in rsvps.items() if state == "waiting"),
                     key=lambda user: (rsvps[user][1] or 0, user))
    maybe = sorted(user for user, (state, _) in rsvps.items() if state == "maybe")
    return SessionView(session=session, card=card, counts=sessions.counts_of(conn, session.id),
                       going=actors(going), waiting=actors(waiting), maybe=actors(maybe),
                       scrubbed=scrubbed, provisional=provisional)


def view_by_id(conn: sqlite3.Connection, adapter: str, session_id: int, **flags: bool) -> SessionView | None:
    """The view of a stored session by id, or None when the session or its card is gone."""
    found = _read(conn, session_id)
    if found is None:
        return None
    session, card = found
    return view_of(conn, adapter, session, card, **flags)


async def _show_edit(deps: Deps, session_id: int, scope_sub_id: int | None) -> None:
    """Edits the stored message to the session's current state. The adapter re-reads the state under its edit lock,
    so the view here only describes what changed."""
    view = await deps.db.run(lambda c: view_by_id(c, deps.chat.name, session_id))
    if view is not None:
        await deps.chat.update(SurfaceRef("session", session_id, scope_sub_id), view)


async def _notify_attendees(deps: Deps, session_id: int, *, reason: str, exclude: str | None) -> None:
    attendees = await deps.db.run(lambda c: sessions.attendees(c, session_id))
    for user_id in attendees:
        if user_id != exclude:
            await deps.chat.notify(ActorRef(deps.chat.name, user_id), Notice(reason, session_id=session_id))


def _may_change(deps: Deps, session: Session, actor: ActorRef) -> bool:
    return actor.id == session.proposer_id or deps.admins.is_admin(actor)


async def _find(deps: Deps, session_id: int) -> Session | None:
    return await deps.db.run(lambda c: sessions.get(c, session_id))


# Propose -----------------------------------------------------------------------------------------------------------

async def propose_session(deps: Deps, *, actor: ActorRef, card_id: int, scope_sub_id: int | None, slot: int,
                          channel_id: str, guild_id: str, maybe: Sequence[str] = (),
                          proposer_cap: bool = True) -> Done | Refused:
    """Stores a session at `slot` with the proposer going, then shows it. A failed show deletes the row. The caller
    holds no card lock. The target is read by the caller before the lock, and it is checked again here."""
    async with deps.locks.get(card_id):
        fresh = await deps.db.run(lambda c: cards.get_by_id(c, card_id))
        if fresh is None or fresh.state != "live":
            return Refused("card_not_live")
        scope = await deps.db.run(lambda c: scope_of(c, fresh, scope_sub_id))
        if scope is None:
            return Refused("scope_gone")
        if deps.channel_for(fresh, scope) != channel_id:
            return Refused("target_changed")   # the card changed since the target was read
        now = int(deps.clock())
        length = deps.settings.length_seconds
        try:
            session_id = await deps.db.run(lambda c: sessions.add(
                c, card_id=card_id, guild_id=guild_id, channel_id=channel_id, starts_at=slot, ends_at=slot + length,
                proposer_id=actor.id, now=now, maybe=tuple(maybe), scope_sub_id=scope_sub_id,
                proposer_cap=proposer_cap))
        except sessions.SessionCapReached as exc:
            return Refused(f"cap_{exc.kind}")
        except Exception as exc:  # noqa: BLE001 - nothing is stored and nothing is shown
            log_event(log, "session_store_failed", level=logging.WARNING, card_id=card_id,
                      reason=type(exc).__name__)
            return Refused("store_failed")
        # Store first, then show. The view is read from the stored row, as the show renders it.
        view = await deps.db.run(lambda c: view_by_id(c, deps.chat.name, session_id, provisional=True))
        outcome = await deps.chat.show(SurfaceRef("session", session_id, scope_sub_id), view)
        if outcome is not ShowOutcome.OK:
            await deps.db.run(lambda c: sessions.delete(c, session_id))
            return Refused("show_failed")
    return Done(session_id)


# RSVP --------------------------------------------------------------------------------------------------------------

async def set_rsvp(deps: Deps, *, actor: ActorRef, session_id: int, choice: rsvp.Choice, present: bool,
                   via_sub_id: int | None = None, holder: Holder | None = None) -> Done | Refused:
    """An RSVP reaction was added (`present`) or removed on a session. The presence row and the states change in one
    transaction under the card lock, only while the session is upcoming. Afterwards the message is edited (when this
    is still the newest change) and each promoted user is told. `holder` is set when the adapter found a removal still
    held elsewhere: the removal is then ignored and only the origin moves."""
    found = await _find(deps, session_id)
    if found is None:
        return Refused("unknown")
    now = int(deps.clock())

    def tx(c: sqlite3.Connection) -> tuple[Session, Card, rsvp.Outcome] | str:
        current = _read(c, session_id)
        if current is None or current[0].state != "upcoming":
            return "not_upcoming"   # frozen once ended or cancelled
        session, card = current
        if holder is not None:
            sessions.set_presence_via(c, session_id, actor.id, holder.origin)
            deps.origins.after_hold(c, session_id, actor.id)
            return "held_elsewhere"
        changed = (sessions.add_presence(c, session, actor.id, choice, now, via_sub_id=via_sub_id) if present
                   else sessions.remove_presence(c, session_id, actor.id, choice))
        if present:
            deps.origins.after_presence(c, session_id, actor.id, choice, via_sub_id)
        if not changed:
            return "unchanged"
        return session, card, sessions.recompute(c, session, sessions.effective_seats(session, card), now)

    async with deps.locks.get(found.card_id):
        result = await deps.db.run(tx)
        if isinstance(result, str):
            return Refused(result)
        ticket = deps.tickets.stamp(session_id)
    session, _card, outcome = result
    log_event(log, "rsvp_changed", session_id=session_id, card_id=session.card_id, action=choice,
              outcome="added" if present else "removed", count=len(outcome.promoted))
    if deps.tickets.is_latest(session_id, ticket):
        await _show_edit(deps, session_id, session.scope_sub_id)
    for user_id in outcome.promoted:
        await deps.chat.notify(ActorRef(deps.chat.name, user_id), Notice("session_promoted", session_id=session_id))
    return Done(session_id)


# Cancel, move, series, location, seats -----------------------------------------------------------------------------

async def cancel_session(deps: Deps, *, actor: ActorRef, session_id: int) -> Done | Refused:
    found = await _find(deps, session_id)
    if found is None:
        return Refused("unknown")
    if not _may_change(deps, found, actor):
        return Refused("not_allowed")
    now = int(deps.clock())
    async with deps.locks.get(found.card_id):
        cancelled = await deps.db.run(lambda c: cancel_tx(c, session_id, now))
    if cancelled is None:
        return Refused("not_upcoming")
    await _show_edit(deps, session_id, found.scope_sub_id)
    await _notify_attendees(deps, session_id, reason="session_cancelled", exclude=actor.id)
    return Done(session_id)


def _move_tx(conn: sqlite3.Connection, session_id: int, starts: int) -> tuple[Session, Card] | None:
    """Moves an upcoming session, keeping the length it has now (read in this transaction)."""
    current = _read(conn, session_id)
    if current is None or current[0].state != "upcoming":
        return None
    session = current[0]
    length = session.ends_at - session.starts_at
    if not sessions.move_if(conn, session_id, starts_at=starts, ends_at=starts + length):
        return None
    return _read(conn, session_id)


async def _edit_while_upcoming(deps: Deps, session_id: int, scope_sub_id: int | None) -> bool:
    """Edits after a change, then reads the state again. A deleted message cancels the session through the adapter's
    hook, so the caller must not announce the change when this returns False."""
    await _show_edit(deps, session_id, scope_sub_id)
    after = await _find(deps, session_id)
    return after is not None and after.state == "upcoming"


async def move_session(deps: Deps, *, actor: ActorRef, session_id: int, starts_at: int) -> Done | Refused:
    found = await _find(deps, session_id)
    if found is None:
        return Refused("unknown")
    if not _may_change(deps, found, actor):
        return Refused("not_allowed")
    if found.state != "upcoming":
        return Refused("not_upcoming")
    async with deps.locks.get(found.card_id):
        moved = await deps.db.run(lambda c: _move_tx(c, session_id, starts_at))
    if moved is None:
        return Refused("not_upcoming")
    if not await _edit_while_upcoming(deps, session_id, found.scope_sub_id):
        return Refused("not_upcoming")
    await _notify_attendees(deps, session_id, reason="session_moved", exclude=actor.id)
    return Done(session_id)


async def set_series(deps: Deps, *, actor: ActorRef, session_id: int, weekly: bool) -> Done | Refused:
    found = await _find(deps, session_id)
    if found is None:
        return Refused("unknown")
    if not _may_change(deps, found, actor):
        return Refused("not_allowed")
    recurrence = "weekly" if weekly else None

    def tx(c: sqlite3.Connection) -> bool:
        current = sessions.get(c, session_id)
        if current is None or current.state != "upcoming":
            return False
        sessions.set_series_recurrence(c, current.series_id, recurrence)
        return True

    async with deps.locks.get(found.card_id):
        done = await deps.db.run(tx)
    return Done(session_id) if done else Refused("not_upcoming")


async def set_location(deps: Deps, *, actor: ActorRef, session_id: int, location: str | None) -> Done | Refused:
    found = await _find(deps, session_id)
    if found is None:
        return Refused("unknown")
    if not _may_change(deps, found, actor):
        return Refused("not_allowed")
    async with deps.locks.get(found.card_id):
        changed = await deps.db.run(lambda c: sessions.set_location_if(c, session_id, location))
    if not changed:
        return Refused("not_upcoming")
    if not await _edit_while_upcoming(deps, session_id, found.scope_sub_id):
        return Refused("not_upcoming")
    return Done(session_id)


def _seats_tx(conn: sqlite3.Connection, session_id: int, seats: int | None, now: int
              ) -> tuple[Session, Card, rsvp.Outcome] | None:
    """Sets the seats and recomputes the states in one transaction. Lowering seats never demotes a going user."""
    current = _read(conn, session_id)
    if current is None or current[0].state != "upcoming":
        return None
    if not sessions.set_seats_if(conn, session_id, seats):
        return None
    reread = _read(conn, session_id)   # re-read after the write, in the same transaction
    if reread is None:
        return None
    fresh, card = reread
    return fresh, card, sessions.recompute(conn, fresh, sessions.effective_seats(fresh, card), now)


async def set_seats(deps: Deps, *, actor: ActorRef, session_id: int, seats: int | None) -> Done | Refused:
    found = await _find(deps, session_id)
    if found is None:
        return Refused("unknown")
    if not _may_change(deps, found, actor):
        return Refused("not_allowed")
    now = int(deps.clock())
    async with deps.locks.get(found.card_id):
        result = await deps.db.run(lambda c: _seats_tx(c, session_id, seats, now))
    if result is None:
        return Refused("not_upcoming")
    _fresh, _card, outcome = result
    if not await _edit_while_upcoming(deps, session_id, found.scope_sub_id):
        return Refused("not_upcoming")
    for user_id in outcome.promoted:
        await deps.chat.notify(ActorRef(deps.chat.name, user_id), Notice("session_promoted", session_id=session_id))
    return Done(session_id)


# The card-wide cancel ----------------------------------------------------------------------------------------------

async def cancel_card_sessions_locked(deps: Deps, *, card_id: int, actor: ActorRef,
                                      scope: int | None | AllScopes = ALL_SCOPES) -> int:
    """Cancels the card's upcoming sessions and stops their series, then edits each message and tells its attendees
    except `actor`. `scope` limits it to one scope (None is the home card, an id a subscription). The caller holds the
    card's lock, and nothing here takes it."""
    now = int(deps.clock())

    def cancel_all(conn: sqlite3.Connection) -> list[tuple[int, int | None]]:
        card = cards.get_by_id(conn, card_id)
        if card is None:
            return []
        # The series stop with the cancel: an occurrence that has already ended is not upcoming, but its successor is
        # still due, so every weekly series in the scope is cleared whatever each occurrence's state.
        if isinstance(scope, AllScopes):
            upcoming = sessions.upcoming_for_card(conn, card_id)
            cleared = sessions.clear_card_series(conn, card_id)
            reason = "card_cancelled"
        else:
            upcoming = sessions.upcoming_for_scope(conn, card_id, scope)
            cleared = sessions.clear_scope_series(conn, card_id, scope)
            reason = "scope_cancelled"
        if cleared:
            log_event(log, "session_series_cleared", card_id=card_id, count=cleared, reason=reason)
        done: list[tuple[int, int | None]] = []
        for session in upcoming:
            if sessions.cancel_if(conn, session.id, now):
                done.append((session.id, session.scope_sub_id))
        return done

    cancelled: list[tuple[int, int | None]] = await deps.db.run(cancel_all)
    for session_id, scope_sub_id in cancelled:
        await _show_edit(deps, session_id, scope_sub_id)
        await _notify_attendees(deps, session_id, reason="session_cancelled", exclude=actor.id)
    log_event(log, "session_card_cancelled", card_id=card_id, count=len(cancelled))
    return len(cancelled)


