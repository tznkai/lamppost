# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The poll use cases: start, vote, the schedule and runoff, close, the `!poll` changes (sort, shown, extend).

The core decides; the chat adapter renders. Every decision reads the store: a change is one compare-and-set transaction
under the card's lock (the poll's own lock for schedule and runoff), and it reads the poll again inside that transaction. A stored
poll with no message is not shown: the adapter's `is_shown` predicate says whether a poll has its message bound, and
every path that could act on a poll the viewer can see (a vote, a due close, a reminder) checks it. Nothing here
imports the chat adapter or reads its tables.

Store, then show: a new poll is stored under the card lock, then shown through `chat.show`. A failed show deletes the
row. The ballots, the notes and the poller's kick come after the lock is released.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from functools import partial
from typing import Protocol

from lamppost.domain import cards, poll_count, poll_letters, poll_reply, polls, subscriptions
from lamppost.domain.cards import Card
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.locks import CardLocks
from lamppost.domain.poll_recipients import Recipients, combined
from lamppost.domain.policy import Admins
from lamppost.domain.scope import Scope, scope_of
from lamppost.logs import log_event
from lamppost.ports import (
    ActorRef,
    Delivery,
    Done,
    FollowersUnavailable,
    Notice,
    PlaceRef,
    Refused,
    RoleRef,
    ShowOutcome,
    SurfaceRef,
)
from lamppost.store.db import Database
from lamppost.views import PollView

log = logging.getLogger(__name__)

MIN_RUNOFF_SECONDS = 900   # a runoff must have at least this long to run, or it is refused (it would close too soon)
# A runoff closes this much before its earliest candidate's usability boundary (one hour before it). The poller closes a
# due poll on the first tick at or after closes_at, which can be late, and the close ranks usable options at the time it
# runs. The margin keeps the earliest candidate usable when a late tick closes the runoff.
RUNOFF_CLOSE_MARGIN = 600
LEAD_SECONDS = poll_count.LEAD_SECONDS
SCHEDULE = "schedule"
RUNOFF = "runoff"


# Values --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PollSettings:
    """The poll settings the core reads. The adapter takes them from its configuration."""
    length_seconds: int           # POLL_LENGTH_SECONDS
    max_length_seconds: int       # POLL_MAX_LENGTH_SECONDS, the creation cap and the `!poll extend` cap
    ballot_size: int              # POLL_BALLOT_SIZE
    max_recipients: int           # POLL_MAX_RECIPIENTS
    reminders: bool               # POLL_REMINDER
    tz: tzinfo                    # the session time zone, for typed times


@dataclass(frozen=True)
class FollowRoute:
    """Where one group of recipients comes from: the holders of `role` in `place`. `key` is None for the scope's own
    role, or the both subscription's id for a copy's role."""
    key: int | None
    place: PlaceRef
    role: RoleRef


@dataclass(frozen=True)
class Unreadable:
    """A route whose holders could not be read. `reason` is a reason key."""
    reason: str


@dataclass(frozen=True)
class Closed:
    poll_id: int
    card_id: int
    outcome: str                  # "winner" | "none" | "removed"


@dataclass(frozen=True)
class Scheduled:
    """What the adapter's publish returns for a schedule session: the stored session, or the reason it was refused."""
    session_id: int | None = None
    reason: str | None = None     # "post", "scope", "no_channel", "cap_proposer" or "cap_card"


@dataclass(frozen=True)
class Voted:
    letters: tuple[str, ...]      # the voter's picks after the write, in pick order, as letters
    added: int                    # options this reply added


@dataclass(frozen=True)
class VoteRefused:
    reason: str                   # "closed", "not_recipient", "full", or a poll_reply / session_time refusal key
    index: int | None = None      # the 1-based item of a poll_reply refusal


class PollChat(Protocol):
    """The part of the chat port the poll use cases call. The adapter's poll post implements it."""

    name: str

    async def show(self, surface: SurfaceRef, view: PollView) -> ShowOutcome:
        """Posts a new poll's message and binds it. Always posts."""
        ...

    async def update(self, surface: SurfaceRef, view: PollView) -> ShowOutcome:
        """Brings the poll's message up to date. The adapter may debounce it."""
        ...

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        """One DM to this actor with the wording for the notice's reason, or a poll ballot."""
        ...

    async def followers(self, routes: Sequence[FollowRoute]) -> dict[int | None, list[str] | Unreadable]:
        """The holders of each route's role, as ascending user ids, read once for every route. A failed read of the
        scope's own route raises FollowersUnavailable; a failed far route is an Unreadable entry instead."""
        ...

    async def after_publish(self, card_id: int) -> None:
        """Runs after the card lock is released (the adapter posts a home poll's mirrors here)."""
        ...

    async def closed(self, closed: Closed) -> None:
        """Runs after a committed close, outside the card lock (the adapter flushes the message and seeds the winner)."""
        ...

    async def reminder_text(self, poll_id: int, user_id: str) -> str | None:
        """The halfway reminder's text for one recipient, or None when there is none to send. It raises when the text cannot
        be built. The core asks before it marks the ballot, so a reminder that cannot be written is never marked."""
        ...


def _nothing() -> None:
    return None


def _no_channel(card: Card, scope: Scope) -> str | None:
    return None


async def _no_target(card: Card, scope: Scope) -> tuple[tuple[str, str] | None, str | None]:
    return None, "no_channel"


def _always_shown(conn: sqlite3.Connection, poll_id: int) -> bool:
    return True


class _PollLock:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0


class PollLocks:
    """One lock per poll, for the schedule and runoff actions. An entry lives only while some coroutine holds or waits for it."""

    def __init__(self) -> None:
        self._entries: dict[int, _PollLock] = {}

    @asynccontextmanager
    async def get(self, poll_id: int) -> AsyncIterator[None]:
        entry = self._entries.get(poll_id)
        if entry is None:
            entry = self._entries[poll_id] = _PollLock()
        entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            entry.users -= 1
            if entry.users == 0:
                del self._entries[poll_id]


@dataclass(frozen=True)
class Deps:
    """The use-case bundle. `is_shown(conn, poll_id)` is the adapter's binding check (a poll with its message bound); the
    core passes the connection it is in. `checked_target` and `channel_for` are supplied by the adapter, which owns the
    Fluxer channel lookups. `publish` posts a schedule session through the session flow."""
    db: Database
    locks: CardLocks
    chat: PollChat
    clock: Callable[[], float]
    is_shown: Callable[[sqlite3.Connection, int], bool] = _always_shown
    admins: Admins | None = None
    settings: PollSettings | None = None
    backoff: DmBackoff | None = None
    kick: Callable[[], None] = _nothing
    channel_for: Callable[[Card, Scope], str | None] = _no_channel
    checked_target: Callable[[Card, Scope], Awaitable[tuple[tuple[str, str] | None, str | None]]] = _no_target
    publish: Callable[..., Awaitable[Scheduled]] | None = None
    poll_locks: PollLocks = field(default_factory=PollLocks)


def settings_of(deps: Deps) -> PollSettings:
    if deps.settings is None:
        raise RuntimeError("the poll settings are not wired for this use")
    return deps.settings


class _MembersRefused(Exception):
    """The scope's own member list could not be read, so the start is refused."""


# Reads ---------------------------------------------------------------------------------------------------------------

def view_by_id(conn: sqlite3.Connection, poll_id: int) -> PollView | None:
    """The poll as the chat port renders it, read in the caller's transaction. None when the poll or its card is gone."""
    poll = polls.get(conn, poll_id)
    if poll is None:
        return None
    card = cards.get_by_id(conn, poll.card_id)
    if card is None:
        return None
    recipients, answered = polls.ballot_counts(conn, poll_id)
    return PollView(poll=poll, card_title=card.title, options=tuple(polls.options(conn, poll_id)),
                    votes=tuple(polls.votes(conn, poll_id)), recipients=recipients, answered=answered)


def _surface(poll: polls.Poll) -> SurfaceRef:
    return SurfaceRef("poll", poll.id, poll.scope_sub_id)


async def _notify(deps: Deps, user_id: str, reason: str, *, poll_id: int | None = None,
                  counts: dict[str, int] | None = None) -> None:
    await deps.chat.notify(ActorRef(deps.chat.name, user_id),
                           Notice(reason, poll_id=poll_id, counts=counts or {}))


async def _refresh(deps: Deps, poll_id: int) -> None:
    """Brings the poll's message up to date after a committed change."""
    view = await deps.db.run(lambda c: view_by_id(c, poll_id))
    if view is not None:
        await deps.chat.update(_surface(view.poll), view)


def _refuse(card_id: int, reason: str) -> Refused:
    log_event(log, "poll_flow", outcome="refused", card_id=card_id, reason=reason)
    return Refused(reason)


def _refused_poll(poll_id: int, action: str, reason: str) -> Refused:
    log_event(log, "poll_" + action, outcome="refused", poll_id=poll_id, reason=reason)
    return Refused(reason)


def _is_admin(deps: Deps, actor: ActorRef) -> bool:
    return deps.admins is not None and deps.admins.is_admin(actor)


# Start and store-then-show -------------------------------------------------------------------------------------------

async def start_poll(deps: Deps, *, actor: ActorRef, card_id: int, scope_sub_id: int | None,
                     starts: Sequence[int]) -> Done | Refused:
    """A ballot press on a scope: an approval poll with one option per offered start, the presser as its starter. Refused in
    backoff. The adapter has checked that the card is live and that the press is on this scope."""
    if deps.backoff is not None and deps.backoff.blocked(actor):
        return _refuse(card_id, "backoff")
    options = [(starts_at, "offered") for starts_at in starts]
    return await open_poll(deps, card_id=card_id, starter_id=actor.id, presser_id=actor.id, kind="approval",
                           parent_poll_id=None, options=options, scope_sub_id=scope_sub_id)


async def open_poll(deps: Deps, *, card_id: int, starter_id: str, presser_id: str, kind: str,
                    parent_poll_id: int | None, options: Sequence[tuple[int, str]], closes_at: int | None = None,
                    scope_sub_id: int | None = None) -> Done | Refused:
    """Stores a poll with its options and one ballot per recipient under the card's lock, then shows it. A failed show
    removes the row and tells the presser. After the lock: the mirrors, the ballots, the notes and the kick. `closes_at`
    is the close time, or None for now plus the poll length."""
    settings = settings_of(deps)
    card = await deps.db.run(lambda c: cards.get_by_id(c, card_id))
    if card is None or card.state != "live":
        return _refuse(card_id, "card")
    resolved = await deps.db.run(lambda c: scope_of(c, card, scope_sub_id))
    if resolved is None:
        await _notify(deps, presser_id, "poll_scope_gone")
        return _refuse(card.id, "scope")
    target, reason = await deps.checked_target(card, resolved)
    if target is None:
        await _notify(deps, presser_id, "poll_no_channel")
        return _refuse(card.id, reason or "no_channel")
    channel_id, guild_id = target
    existing = await deps.db.run(lambda c: _shown_open(c, deps, card.id, scope_sub_id))
    if existing is not None:
        await _notify(deps, presser_id, "poll_already_open", poll_id=existing.id)
        return _refuse(card.id, "open")

    now = int(deps.clock())
    closes = now + settings.length_seconds if closes_at is None else closes_at
    try:
        recipients, has_role = await _recipients(deps, card, starter_id, resolved)
    except _MembersRefused:
        await _notify(deps, presser_id, "poll_try_later")
        log_event(log, "poll_flow", outcome="refused", card_id=card.id, reason="members")
        return Refused("members_unavailable")

    async with deps.locks.get(card.id):
        fresh = await deps.db.run(lambda c: cards.get_by_id(c, card.id))
        if fresh is None or fresh.state != "live":
            await _notify(deps, presser_id, "poll_post_failed")
            return _refuse(card.id, "card_changed")
        fresh_scope = await deps.db.run(lambda c: scope_of(c, fresh, scope_sub_id))
        if fresh_scope is None:
            await _notify(deps, presser_id, "poll_scope_gone")
            return _refuse(card.id, "scope")
        if deps.channel_for(fresh, fresh_scope) != channel_id:
            await _notify(deps, presser_id, "poll_post_failed")
            return _refuse(card.id, "card_changed")
        again = await deps.db.run(lambda c: _shown_open(c, deps, card.id, scope_sub_id))
        if again is not None:
            await _notify(deps, presser_id, "poll_already_open", poll_id=again.id)
            return _refuse(card.id, "open")
        # Store first, then show: the poll, its options and its ballots are stored under this lock before the message is
        # shown, so a failed show removes them under the same lock. Nothing is bound yet, so the poll is not reachable.
        try:
            poll_id = await deps.db.run(partial(
                polls.create, card_id=card.id, guild_id=guild_id, channel_id=channel_id, starter_id=starter_id,
                kind=kind, parent_poll_id=parent_poll_id, now=now, closes_at=closes,
                ballot_size=settings.ballot_size, options=list(options), recipients=recipients.user_ids,
                scope_sub_id=scope_sub_id, via=recipients.via))
        except Exception as exc:  # noqa: BLE001 - nothing is posted yet, so only the presser is told
            log_event(log, "poll_store_failed", level=logging.WARNING, card_id=card.id, reason=type(exc).__name__)
            await _notify(deps, presser_id, "poll_post_failed")
            return _refuse(card.id, "store")
        if poll_id is None:   # an open poll holds the scope: a shown one, or the unbound leftover of a failed undo
            stored = await deps.db.run(lambda c: _shown_open(c, deps, card.id, scope_sub_id))
            if stored is not None:
                await _notify(deps, presser_id, "poll_already_open", poll_id=stored.id)
            else:   # the leftover has no message to link; startup removes it, so the presser can try again later
                await _notify(deps, presser_id, "poll_try_later")
            return _refuse(card.id, "open")
        view = await deps.db.run(lambda c: view_by_id(c, poll_id))
        shown = ShowOutcome.FAILED if view is None else await deps.chat.show(
            SurfaceRef("poll", poll_id, scope_sub_id), view)
        if shown is not ShowOutcome.OK:
            await _undo(deps, poll_id)
            await _notify(deps, presser_id, "poll_post_failed")
            return _refuse(card.id, "post")

    await deps.chat.after_publish(card.id)
    for uid in recipients.user_ids:
        delivery = await deps.chat.notify(ActorRef(deps.chat.name, uid), Notice("poll_ballot", poll_id=poll_id))
        if delivery is Delivery.UNDELIVERABLE:
            await deps.db.run(partial(polls.mark_dm_failed, poll_id=poll_id, user_id=uid))
    await _refresh(deps, poll_id)
    if recipients.left_out or not has_role:
        await _notify(deps, presser_id, "poll_notes", poll_id=poll_id,
                      counts={"left_out": recipients.left_out, "no_role": 0 if has_role else 1})
    deps.kick()
    log_event(log, "poll_started", poll_id=poll_id, card_id=card.id, count=len(recipients.user_ids))
    return Done(poll_id)


async def _undo(deps: Deps, poll_id: int) -> None:
    """Removes a stored poll whose message was not shown. A failure is logged and not raised: the row is then left
    unbound, and startup removes it."""
    try:
        await deps.db.run(partial(polls.delete_open, poll_id=poll_id))
    except Exception as exc:  # noqa: BLE001 - logged; startup removes an unbound open poll
        log_event(log, "poll_undo_failed", level=logging.WARNING, poll_id=poll_id, reason=type(exc).__name__)


def _shown_open(conn: sqlite3.Connection, deps: Deps, card_id: int, scope_sub_id: int | None) -> polls.Poll | None:
    """The open poll of a scope when it is shown. A stored poll that is still waiting for its message does not count."""
    poll = polls.open_for_scope(conn, card_id, scope_sub_id)
    return poll if poll is not None and deps.is_shown(conn, poll.id) else None


async def _recipients(deps: Deps, card: Card, starter: str, scope: Scope) -> tuple[Recipients, bool]:
    """The starter, then the holders of the scope's own role, then (for a home scope) the holders of each both copy's role,
    capped. One read per call through the port. Raises _MembersRefused when the scope's own list cannot be read; a far
    copy that cannot be read is skipped and logged by subscription. The flag says whether a follow role exists."""
    routes: list[FollowRoute] = []
    if scope.role is not None:
        routes.append(FollowRoute(None, PlaceRef(deps.chat.name, scope.role.guild_id),
                                  RoleRef(deps.chat.name, scope.role.role_id)))
    far: list[FollowRoute] = []
    if scope.sub_id is None:
        far = await deps.db.run(lambda c: [FollowRoute(sub.id, PlaceRef(deps.chat.name, role.guild_id),
                                                       RoleRef(deps.chat.name, role.role_id))
                                           for sub in subscriptions.list_both(c, card.id)
                                           if (role := cards.get_subscription_role(c, sub.id)) is not None])
        far.sort(key=lambda route: route.key or 0)
    routes.extend(far)
    holders: dict[int | None, list[str] | Unreadable] = {}
    if routes:
        try:
            holders = await deps.chat.followers(routes)
        except FollowersUnavailable as exc:
            raise _MembersRefused(exc.reason) from exc
    home: list[str] = []
    if scope.role is not None:
        own = holders.get(None)
        if not isinstance(own, list):
            raise _MembersRefused("unreadable")
        home = own
    groups: list[tuple[int | None, Sequence[str]]] = [(None, home)]
    for route in far:
        got = holders.get(route.key)
        if isinstance(got, Unreadable):
            log_event(log, "poll_members_failed", level=logging.WARNING, sub_id=route.key, reason=got.reason)
        elif got is not None:
            groups.append((route.key, got))
    found = combined(groups, starter_id=starter, cap=settings_of(deps).max_recipients)
    return found, scope.role is not None or bool(far)


# Vote ----------------------------------------------------------------------------------------------------------------

class _Full(Exception):
    """Raised inside the vote transaction when the poll has no room for a typed time. db.run rolls back every option this
    reply had already added, and the vote is refused as full."""


def _vote_tx(conn: sqlite3.Connection, deps: Deps, *, poll_id: int, user_id: str, content: str, now: datetime,
             tz: tzinfo) -> Voted | VoteRefused:
    """One reply, parsed and written in the caller's transaction: the options it adds and the replaced picks commit
    together or not at all. A poll with no message is closed to votes. The write is compare-and-set on the poll being open."""
    poll = polls.get(conn, poll_id)
    if poll is None or poll.state != "open" or not deps.is_shown(conn, poll_id):
        return VoteRefused("closed")
    if polls.ballot(conn, poll_id, user_id) is None:
        return VoteRefused("not_recipient")
    options = polls.options(conn, poll_id)
    letters = {poll_letters.letter(o.position): o.id for o in options}
    reply = poll_reply.parse(content, runoff=poll.is_runoff, now=now, tz=tz, letters=letters)
    if isinstance(reply, poll_reply.Refusal):
        return VoteRefused(reply.reason, reply.index)
    added = 0
    if isinstance(reply, poll_reply.Clear):
        ids: list[int] = []
    elif isinstance(reply, poll_reply.All):
        ids = [o.id for o in options[: poll.ballot_size]]
    else:
        ids = []
        for item in reply.items:
            if isinstance(item, poll_reply.Letter):
                option_id = item.option_id
            else:
                try:
                    option_id, created = polls.add_option(conn, poll_id, starts_at=item.starts_at, origin="typed")
                except polls.TooManyOptions:
                    raise _Full from None
                added += int(created)
            if option_id not in ids:
                ids.append(option_id)
    if not polls.replace_picks_if_open(conn, poll_id, user_id, ids, ranked=poll.is_runoff):
        return VoteRefused("closed")
    positions = {o.id: o.position for o in polls.options(conn, poll_id)}
    return Voted(tuple(poll_letters.letter(positions[option_id]) for option_id in ids), added)


async def vote(deps: Deps, *, actor: ActorRef, poll_id: int, content: str) -> Voted | VoteRefused:
    """Parses and stores one reply from a recipient, then refreshes the poll's message. The adapter answers the reply."""
    settings = settings_of(deps)
    now = datetime.fromtimestamp(deps.clock(), settings.tz)
    try:
        result = await deps.db.run(lambda c: _vote_tx(c, deps, poll_id=poll_id, user_id=actor.id, content=content,
                                                      now=now, tz=settings.tz))
    except _Full:
        result = VoteRefused("full")
    if isinstance(result, VoteRefused):
        outcome = "closed" if result.reason == "closed" else "refused"
        log_event(log, "poll_vote", outcome=outcome, poll_id=poll_id, reason=result.reason, count=0)
        return result
    log_event(log, "poll_vote", outcome="voted", poll_id=poll_id, count=result.added)
    # The vote is committed, so the message is refreshed before the answer is sent.
    await _refresh(deps, poll_id)
    return result


# Schedule and runoff ---------------------------------------------------------------------------------------

async def poll_action(deps: Deps, *, actor: ActorRef, poll_id: int, action: str) -> Done | Refused:
    """The schedule (`SCHEDULE`) or runoff (`RUNOFF`) action on a closed poll, pressed on its message. Only the starter or
    an admin acts. The action runs under the poll's own lock, after the re-read, so schedule and runoff on one poll exclude
    each other. The adapter removes the presser's own mark first."""
    poll = await deps.db.run(lambda c: polls.get(c, poll_id))
    if poll is None or poll.state != "closed":
        return Refused("not_closed")
    if actor.id != poll.starter_id and not _is_admin(deps, actor):
        log_event(log, "poll_action", outcome="not_allowed", poll_id=poll_id)
        return Refused("not_allowed")
    async with deps.poll_locks.get(poll_id):
        if action == SCHEDULE:
            return await _schedule(deps, actor=actor, poll_id=poll_id)
        return await _runoff(deps, actor=actor, poll_id=poll_id)


async def _schedule(deps: Deps, *, actor: ActorRef, poll_id: int) -> Done | Refused:
    """Schedule: posts the winning time as a session, with the starter as proposer and each voter for the winner as an implicit
    maybe. Refused with a reason when the poll has no winner, already has a session, has a runoff, or its winning time is
    under an hour away. Runs under the poll's lock."""
    if deps.publish is None:
        return Refused("unwired")
    view = await deps.db.run(lambda c: view_by_id(c, poll_id))
    if view is None or view.poll.outcome != "winner" or view.poll.session_id is not None:
        return _refused_poll(poll_id, "schedule", "not_schedulable")
    # A runoff started from this poll decides the time, so a session must not be made beside it. Read under the lock.
    runoff = await deps.db.run(lambda c: polls.child_of(c, poll_id))
    if runoff is not None:
        await _notify(deps, actor.id, "poll_schedule_runoff_exists", poll_id=runoff.id)
        return _refused_poll(poll_id, "schedule", "runoff_exists")
    winner = next(option for option in view.options if option.id == view.poll.winner_option_id)
    if winner.starts_at - deps.clock() < LEAD_SECONDS:
        await _notify(deps, actor.id, "poll_too_late")
        return _refused_poll(poll_id, "schedule", "too_late")
    voters = sorted({vote.user_id for vote in view.votes if vote.option_id == winner.id}, key=int)
    scheduled = await deps.publish(view.poll.card_id, view.poll.starter_id, winner.starts_at, maybe=voters,
                                   scope_sub_id=view.poll.scope_sub_id)
    if scheduled.reason is not None:
        if scheduled.reason == "cap_proposer" and actor.id != view.poll.starter_id:
            # The cap is the starter's, not the presser's: an admin is not told that they have sessions.
            await _notify(deps, actor.id, "poll_starter_at_cap", poll_id=poll_id)
        else:
            await _notify(deps, actor.id, "poll_publish_" + scheduled.reason, poll_id=poll_id)
        return _refused_poll(poll_id, "schedule", "publish")
    linked = await deps.db.run(lambda c: polls.set_session_if_unset(c, poll_id, scheduled.session_id))
    if not linked:   # cannot happen under the poll's lock; logged so that a stray session is visible
        log_event(log, "poll_schedule", level=logging.WARNING, poll_id=poll_id, outcome="unlinked")
        return Refused("unlinked")
    await _refresh(deps, poll_id)
    for uid in sorted({*voters, view.poll.starter_id}, key=int):
        await deps.chat.notify(ActorRef(deps.chat.name, uid),
                               Notice("poll_scheduled", poll_id=poll_id, session_id=scheduled.session_id))
    log_event(log, "poll_scheduled", poll_id=poll_id, session_id=scheduled.session_id, count=len(voters))
    return Done(poll_id)


async def _runoff(deps: Deps, *, actor: ActorRef, poll_id: int) -> Done | Refused:
    """Runoff: starts a runoff of the top three usable times with votes, as options a to c in rank order. The runoff keeps the
    parent's starter and closes at the earlier of the poll length and the earliest candidate less an hour and the margin.
    Refused when the winner is already scheduled, a runoff exists, fewer than two usable times have votes, or less than
    MIN_RUNOFF_SECONDS would remain. Runs under the poll's lock."""
    settings = settings_of(deps)
    view = await deps.db.run(lambda c: view_by_id(c, poll_id))
    if view is None or view.poll.outcome != "winner" or view.poll.is_runoff:
        return _refused_poll(poll_id, "runoff", "not_runoffable")
    if view.poll.session_id is not None:
        await _notify(deps, actor.id, "poll_runoff_scheduled", poll_id=poll_id)
        return _refused_poll(poll_id, "runoff", "scheduled")
    existing = await deps.db.run(lambda c: polls.child_of(c, poll_id))
    if existing is not None:
        await _notify(deps, actor.id, "poll_runoff_exists", poll_id=existing.id)
        return _refused_poll(poll_id, "runoff", "exists")
    now = int(deps.clock())
    by_id = {option.id: option for option in view.options}
    ranked = poll_count.ranked_with_votes(poll_count.usable(view.options, now=now),
                                          [(vote.user_id, vote.option_id) for vote in view.votes])
    top = [by_id[option_id] for option_id, _count in ranked[:3]]
    if len(top) < 2:
        await _notify(deps, actor.id, "poll_runoff_needs_two")
        return _refused_poll(poll_id, "runoff", "needs_two")
    earliest = min(option.starts_at for option in top)
    closes_at = min(now + settings.length_seconds, earliest - LEAD_SECONDS - RUNOFF_CLOSE_MARGIN)
    if closes_at - now < MIN_RUNOFF_SECONDS:
        await _notify(deps, actor.id, "poll_runoff_too_soon", poll_id=poll_id, counts={"ts": earliest})
        return _refused_poll(poll_id, "runoff", "too_soon")
    opened = await open_poll(deps, card_id=view.poll.card_id, starter_id=view.poll.starter_id, presser_id=actor.id,
                             kind="runoff", parent_poll_id=poll_id,
                             options=[(option.starts_at, "offered") for option in top], closes_at=closes_at,
                             scope_sub_id=view.poll.scope_sub_id)
    if not isinstance(opened, Done):
        return opened
    if actor.id != view.poll.starter_id:
        runoff = await deps.db.run(lambda c: polls.get(c, opened.object_id))
        if runoff is not None:
            await _notify(deps, actor.id, "poll_runoff_started", poll_id=runoff.id)
    log_event(log, "poll_runoff_started", poll_id=poll_id, count=len(top))
    return Done(opened.object_id)


# Close ---------------------------------------------------------------------------------------------------------------

def _ranked_ballots(votes: list[polls.Vote]) -> list[list[int]]:
    """Each user's picks in rank order. `polls.votes` is already ordered by user, then rank."""
    ballots: dict[str, list[int]] = {}
    for vote in votes:
        ballots.setdefault(vote.user_id, []).append(vote.option_id)
    return list(ballots.values())


def _close_tx(conn: sqlite3.Connection, *, poll_id: int, now: int, outcome_override: str | None) -> Closed | None:
    """Ranks and closes in the caller's transaction. None when the poll is missing or not open, or when the compare-and-set
    close does not apply."""
    poll = polls.get(conn, poll_id)
    if poll is None or poll.state != "open":
        return None
    winner: int | None = None
    if outcome_override is None:
        usable = poll_count.usable(polls.options(conn, poll_id), now=now)
        votes = polls.votes(conn, poll_id)
        if poll.is_runoff:
            winner = poll_count.instant_runoff(usable, _ranked_ballots(votes)).winner
        else:
            ranked = poll_count.ranked_with_votes(usable, [(v.user_id, v.option_id) for v in votes])
            winner = ranked[0][0] if ranked else None
    outcome = outcome_override or ("winner" if winner is not None else "none")
    if not polls.close_if_open(conn, poll_id, now=now, outcome=outcome, winner_option_id=winner):
        return None
    return Closed(poll_id, poll.card_id, outcome)


async def close_poll(deps: Deps, *, poll_id: int, outcome_override: str | None = None) -> Closed | None:
    """Takes the card lock, closes, releases it, then tells the chat port. None when the poll was not open."""
    poll = await deps.db.run(lambda c: polls.get(c, poll_id))
    if poll is None:
        return None
    async with deps.locks.get(poll.card_id):
        closed = await deps.db.run(partial(_close_tx, poll_id=poll_id, now=int(deps.clock()),
                                           outcome_override=outcome_override))
    if closed is not None:
        await _after_close(deps, closed)
    return closed


async def close_poll_locked(deps: Deps, *, poll_id: int, outcome_override: str | None = None) -> Closed | None:
    """As `close_poll`, for a caller that already holds this poll's card lock (the archive)."""
    closed = await deps.db.run(partial(_close_tx, poll_id=poll_id, now=int(deps.clock()),
                                       outcome_override=outcome_override))
    if closed is not None:
        await _after_close(deps, closed)
    return closed


async def _after_close(deps: Deps, closed: Closed) -> None:
    log_event(log, "poll_closed", poll_id=closed.poll_id, card_id=closed.card_id, outcome=closed.outcome)
    await deps.chat.closed(closed)


# The `!poll` changes -------------------------------------------------------------------------------------------------

def _sort_tx(conn: sqlite3.Connection, poll_id: int, now: int) -> bool:
    """Ranks the options by approval, then soonest, and re-letters them, in one transaction with the read. False when the
    poll is not open."""
    poll = polls.get(conn, poll_id)
    if poll is None or poll.state != "open":
        return False
    options = polls.options(conn, poll_id)
    votes = polls.votes(conn, poll_id)
    order = [option_id for option_id, _count in
             poll_count.approval(options, [(v.user_id, v.option_id) for v in votes])]
    return polls.sort_if_open(conn, poll_id, order, now=now)


async def sort_poll(deps: Deps, *, poll_id: int) -> bool:
    """Re-letters a poll's options by approval. False when the poll is not open."""
    poll = await deps.db.run(lambda c: polls.get(c, poll_id))
    if poll is None:
        return False
    now = int(deps.clock())
    async with deps.locks.get(poll.card_id):
        return await deps.db.run(lambda c: _sort_tx(c, poll_id, now))


async def set_pending_ballot_size(deps: Deps, *, poll_id: int, size: int) -> bool:
    """`!poll shown`: the size takes effect at the next sort. False when the poll is not open."""
    poll = await deps.db.run(lambda c: polls.get(c, poll_id))
    if poll is None:
        return False
    async with deps.locks.get(poll.card_id):
        return await deps.db.run(lambda c: polls.set_pending_ballot_size_if_open(c, poll_id, size))


def _extend_tx(conn: sqlite3.Connection, poll_id: int, seconds: int, cap: int) -> tuple[str, int | None]:
    """Moves closes_at by `seconds`, read in this transaction. The cap is measured from creation. A runoff has a second
    cap: it cannot close after the time that leaves its earliest option its lead and margin, as the runoff's own close
    does. Returns the outcome ("done", "cap", "runoff_cap" or "closed") and the new closes_at when it is done, or the
    latest allowed close for "runoff_cap"."""
    poll = polls.get(conn, poll_id)
    if poll is None or poll.state != "open":
        return "closed", None
    new = poll.closes_at + seconds
    if new - poll.created_at > cap:
        return "cap", None
    if poll.is_runoff:
        earliest = min(option.starts_at for option in polls.options(conn, poll_id))
        limit = earliest - LEAD_SECONDS - RUNOFF_CLOSE_MARGIN
        if new > limit:
            return "runoff_cap", limit
    if not polls.extend_if_open(conn, poll_id, closes_at=new):
        return "closed", None
    return "done", new


async def extend_poll(deps: Deps, *, poll_id: int, seconds: int) -> tuple[str, int | None]:
    """`!poll extend` by `seconds`, capped by the creation cap and, for a runoff, its own cap. See `_extend_tx`."""
    settings = settings_of(deps)
    poll = await deps.db.run(lambda c: polls.get(c, poll_id))
    if poll is None:
        return "closed", None
    async with deps.locks.get(poll.card_id):
        return await deps.db.run(lambda c: _extend_tx(c, poll_id, seconds, settings.max_length_seconds))
