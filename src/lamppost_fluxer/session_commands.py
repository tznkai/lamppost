# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`!session` in DMs, for proposers and admins. Reached only through dm_router, never from a guild channel.

A change is one compare-and-set write under the card's lock, and the session is read again inside that same
transaction, so nothing decided before the lock is trusted as current. The message edit and the DMs run after the lock
is released. The two exceptions are `cancel_card_sessions_locked`, which the archive calls with the lock already held,
and `on_message_gone`, which takes no card lock at all (asyncio locks are not re-entrant)."""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from fluxer_client.events import MessageCreate
from fluxer_client.rest import FluxerREST
from lamppost_fluxer import admin, bindings, card_fields, notify, render, text
from lamppost.domain import sessions
from lamppost.domain import rsvp, session_time
from lamppost_fluxer.card_commands import chunks
from lamppost.domain.locks import CardLocks
from lamppost.domain.cards import Card, CardFieldError
from lamppost_fluxer.config import Config
from lamppost.store.db import Database
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Refused
from lamppost.usecases import sessions as uc
from lamppost.usecases.sessions import ALL_SCOPES, AllScopes, SessionSurfaces
from lamppost_fluxer.session_chat import SessionChat, make_deps
from lamppost_fluxer.session_post import SessionPost
from lamppost.domain.sessions import Session

log = logging.getLogger(__name__)

_NUMBER = re.compile(r"[0-9]{1,10}")
_MESSAGE_LINK = re.compile(r"https?://[^/\s]+/channels/([0-9]{1,25})/([0-9]{1,25})/([0-9]{1,25})/?")
_CHANGES = frozenset({"cancel", "move", "repeat", "location", "seats"})

# A reply and the outcome that is logged with it: "done", or a refusal key that names no user input.
_Reply = tuple[str, str]


def _local(now: float, zone: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(now, zone)


def _counts_text(counts: rsvp.Counts) -> str:
    line = text.SESSION_COUNTS.format(going=counts.going, maybe=counts.maybe)
    if counts.waiting > 0:
        line += text.SESSION_COUNTS_WAITING.format(waiting=counts.waiting)
    return line


_NOT_UPCOMING: _Reply = (text.SESSION_NOT_UPCOMING, "not_upcoming")
_REFUSED: dict[str, _Reply] = {
    "not_allowed": (text.SESSION_NOT_ALLOWED, "not_allowed"),
    "unknown": (text.SESSION_UNKNOWN, "unknown"),
}


def refusal_reply(reason: str) -> _Reply:
    """The reply and the logged outcome for a refused change. A reason with no wording of its own is the lost race that
    reads as "not upcoming", so a change that lost a race is still told as a refusal."""
    return _REFUSED.get(reason, _NOT_UPCOMING)


def _cancelled_text(session: Session, card: Card) -> str:
    return text.SESSION_CANCELLED_DM.format(card=render.escape(card.title), ts=session.starts_at)


class SessionCommands:
    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, locks: CardLocks,
                 session_post: SessionPost, clock: Callable[[], float] = time.time,
                 kick: Callable[[], None] = lambda: None, chat: SessionSurfaces | None = None) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._locks = locks
        self._session_post = session_post
        self._clock = clock
        self._kick = kick
        chat = chat if chat is not None else SessionChat(db=db, rest=rest, config=config, session_post=session_post,
                                                         backoff=session_post.backoff)
        self._deps = make_deps(db=db, locks=locks, chat=chat, config=config, clock=clock)

    def _now(self) -> int:
        return int(self._clock())

    async def _say(self, event: MessageCreate, content: str) -> None:
        await self._rest.send_message(event.channel_id, content=content, allowed_mentions={"parse": []})

    def _log(self, sub: str, outcome: str, session_id: int | None = None) -> None:
        if session_id is None:
            log_event(log, "session_command", command=f"session_{sub}", outcome=outcome)
        else:
            log_event(log, "session_command", command=f"session_{sub}", outcome=outcome, session_id=session_id)

    async def handle(self, args: str, event: MessageCreate) -> None:
        if event.guild_id is not None:   # never answered in a guild channel (AC6.5)
            return
        parts = args.split(maxsplit=2)
        sub = parts[0].lower() if parts else ""
        if sub in ("", "help"):
            await self._say(event, text.SESSION_USAGE)
            return
        if sub == "list":
            if len(parts) > 1:
                await self._say(event, text.SESSION_USAGE)
                return
            await self._list(event)
            return
        if sub not in _CHANGES:
            await self._say(event, text.SESSION_USAGE)
            return
        ref = parts[1] if len(parts) > 1 else ""
        value = parts[2].strip() if len(parts) > 2 else ""
        if not ref:
            await self._say(event, text.SESSION_USAGE)
            return
        session = await self._resolve(ref)
        if session is None:
            await self._say(event, text.SESSION_UNKNOWN)
            self._log(sub, "unknown")
            return
        if not self._may_change(session, event):
            await self._say(event, text.SESSION_NOT_ALLOWED)
            self._log(sub, "not_allowed", session.id)
            return
        if session.state != "upcoming":
            await self._say(event, text.SESSION_NOT_UPCOMING)
            self._log(sub, "not_upcoming", session.id)
            return
        handlers = {"cancel": self._cancel, "move": self._move, "repeat": self._repeat,
                    "location": self._location, "seats": self._seats}
        reply, outcome = await handlers[sub](event, session, value)
        await self._say(event, reply)
        self._log(sub, outcome, session.id)

    def _may_change(self, session: Session, event: MessageCreate) -> bool:
        return event.author_id == session.proposer_id or admin.authorize(event, self._config)

    async def _resolve(self, ref: str) -> Session | None:
        """A session number, or a message link whose message id is the session's. The ids are digits only, from the
        regex, before any lookup."""
        if _NUMBER.fullmatch(ref):
            session_id = int(ref)
            return await self._db.run(lambda conn: sessions.get(conn, session_id))
        link = _MESSAGE_LINK.fullmatch(ref)
        if link is not None:
            message_id = link.group(3)

            def by_message(conn: sqlite3.Connection) -> Session | None:
                session_id = bindings.session_for_message(conn, message_id)
                return None if session_id is None else sessions.get(conn, session_id)

            return await self._db.run(by_message)
        return None

    async def _list(self, event: MessageCreate) -> None:
        if admin.authorize(event, self._config):
            rows = await self._db.run(lambda conn: [
                (session, title, sessions.counts_of(conn, session.id))
                for session, title in sessions.upcoming_with_titles(conn)])
            lines = [text.SESSION_LIST_ALL.format(n=session.id, card=render.escape(title), ts=session.starts_at,
                                                  counts=_counts_text(counts))
                     for session, title, counts in rows]
        else:
            mine = await self._db.run(lambda conn: sessions.upcoming_for_user(conn, event.author_id))
            lines = [text.SESSION_LIST_MINE.format(
                        n=session.id, card=render.escape(title), ts=session.starts_at,
                        state=text.SESSION_STATE[state].format(pos=pos))
                     for session, title, state, pos in mine]
        if not lines:
            await self._say(event, text.SESSION_LIST_EMPTY)
            self._log("list", "empty")
            return
        for chunk in chunks(lines):
            await self._say(event, chunk)
        self._log("list", "done")

    # Changes. Each one calls its core use case, and maps a refusal to the reply and outcome for it.

    def _actor(self, event: MessageCreate) -> ActorRef:
        return notify.actor_of(event.author_id)

    async def _cancel(self, event: MessageCreate, session: Session, _value: str) -> _Reply:
        result = await uc.cancel_session(self._deps, actor=self._actor(event), session_id=session.id)
        if isinstance(result, Refused):
            return refusal_reply(result.reason)
        self._kick()
        return text.SESSION_CANCEL_DONE.format(n=session.id), "done"

    async def _move(self, event: MessageCreate, session: Session, value: str) -> _Reply:
        zone = self._config.session_time_zone
        now = self._clock()
        try:
            when = session_time.parse(value, now=_local(now, zone), tz=zone)
        except session_time.TimeRefused as exc:
            return text.SESSION_TIME_REFUSED[exc.reason] + " " + text.SESSION_TIME_EXAMPLE, exc.reason
        starts = int(when.timestamp())
        result = await uc.move_session(self._deps, actor=self._actor(event), session_id=session.id, starts_at=starts)
        if isinstance(result, Refused):
            return refusal_reply(result.reason)
        self._kick()
        return text.SESSION_MOVE_DONE.format(n=session.id, ts=starts), "done"

    async def _repeat(self, event: MessageCreate, session: Session, value: str) -> _Reply:
        if value == "weekly":
            weekly, reply = True, text.SESSION_REPEAT_ON
        elif value == "off":
            weekly, reply = False, text.SESSION_REPEAT_OFF
        else:
            return text.SESSION_USAGE, "usage"
        result = await uc.set_series(self._deps, actor=self._actor(event), session_id=session.id, weekly=weekly)
        if isinstance(result, Refused):
            return refusal_reply(result.reason)
        return reply.format(n=session.id), "done"

    async def _location(self, event: MessageCreate, session: Session, value: str) -> _Reply:
        if value == "clear":
            location: str | None = None
        else:
            try:
                location = card_fields.text_value("location", value)
            except CardFieldError as err:
                return card_fields.refusal_reply(err), err.rule
        result = await uc.set_location(self._deps, actor=self._actor(event), session_id=session.id, location=location)
        if isinstance(result, Refused):
            return refusal_reply(result.reason)
        return text.SESSION_LOCATION_DONE.format(n=session.id), "done"

    async def _seats(self, event: MessageCreate, session: Session, value: str) -> _Reply:
        if value == "clear":
            seats: int | None = None
        else:
            try:
                seats = card_fields.int_range("seats", value, *card_fields.SEATS_RANGE)
            except CardFieldError as err:
                return card_fields.refusal_reply(err), err.rule
        result = await uc.set_seats(self._deps, actor=self._actor(event), session_id=session.id, seats=seats)
        if isinstance(result, Refused):
            return refusal_reply(result.reason)
        self._kick()
        return text.SESSION_SEATS_DONE.format(n=session.id), "done"

    # The hooks ---------------------------------------------------------------------------------------------------

    async def scrub(self, session: Session) -> None:
        """The purge's scrub of one session message: the closed form with no location. Raises on failure."""
        await self._session_post.scrub(session)

    async def on_message_gone(self, session_id: int) -> None:
        """The SessionPost hook for a 404 on a session's message. Takes no card lock: the cancel is one compare-and-set
        transaction, and the DMs and the poller kick come after it. The message is gone, so it is never edited."""
        now = self._now()
        cancelled = await self._db.run(lambda conn: uc.cancel_tx(conn, session_id, now))
        if cancelled is None:
            return
        session, card = cancelled
        await self._session_post.dm_attendees(session, _cancelled_text(session, card), exclude=None,
                                                  reason="session_cancelled")
        self._kick()
        log_event(log, "session_message_gone", session_id=session_id)

    @property
    def core_deps(self) -> uc.Deps:
        """The core's session use-case bundle, for a core plan that cancels sessions (scope_cleanup.scope_deps)."""
        return self._deps

    async def cancel_card_sessions_locked(self, card_id: int, actor: str, *,
                                          scope: int | None | AllScopes = ALL_SCOPES) -> int:
        """Cancels the card's upcoming sessions and stops their series, then edits each message and DMs its attendees
        except `actor`. `scope` limits the cancel to one scope (None is the home card, an id a subscription). The caller
        holds the card's lock: the use case takes none, and nothing it calls may take one."""
        return await uc.cancel_card_sessions_locked(self._deps, card_id=card_id, actor=notify.actor_of(actor),
                                                    scope=scope)
