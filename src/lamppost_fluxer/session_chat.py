# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer side of the session use cases: shows, edits and deletes a session message, and renders the session
notices. Every REST call goes through `SessionPost`, so the games-channel guard holds. The core decides what changes and
passes a `SessionView` or a `Notice`; the wording and the jump links are made here."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fluxer_client.ids import is_snowflake
from fluxer_client.rest import FluxerHTTPError, FluxerREST
from lamppost.domain import cards, sessions
from lamppost.domain.cards import Card
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.sessions import Session
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Delivery, Notice, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.usecases.sessions import Deps, SessionSettings, Tickets
from lamppost.views import SessionView
from lamppost_fluxer import bindings, notify, render, text
from lamppost_fluxer.config import Config
from lamppost_fluxer.dm_backoff import DmBackoff
from lamppost_fluxer.scope import scope_target
from lamppost_fluxer.session_post import SessionPost

log = logging.getLogger(__name__)

NAME = "fluxer"
# The notices that bypass the DM backoff: the same rule as the adapter's DMs before the move.
BYPASS_NOTICES = frozenset({"session_promoted", "session_cancelled", "session_moved", "session_series_stopped"})
# The notices to an admin: one DM per admin, with no DM backoff, as `notify.dm_admins` has always sent them.
ADMIN_NOTICES = frozenset({"session_headsup"})


def _failure_fields(exc: Exception) -> dict[str, Any]:
    """The loggable part of a failure: the HTTP status, or else the exception's type name. Never its message text."""
    if isinstance(exc, FluxerHTTPError):
        return {"status": exc.status}
    return {"reason": type(exc).__name__}


def _read(conn: Any, session_id: int) -> tuple[Session, Card] | None:
    session = sessions.get(conn, session_id)
    if session is None:
        return None
    card = cards.get_by_id(conn, session.card_id)
    return None if card is None else (session, card)


class SessionChat:
    """The session surfaces and notices of the Fluxer adapter. `FluxerChat` delegates its session calls here."""

    name = NAME

    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, session_post: SessionPost,
                 backoff: DmBackoff | None = None) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._post = session_post
        self._backoff = backoff

    async def show(self, surface: SurfaceRef, view: Any) -> ShowOutcome:
        """Posts the session in its own channel and binds the message. A failure posts nothing that stays: a message
        that cannot be bound is deleted, and the core then deletes the row."""
        if surface.kind != "session" or not isinstance(view, SessionView):
            return ShowOutcome.FAILED
        session = view.session
        try:
            sent = await self._post.send_session(session.channel_id, self._render(view))
        except Exception as exc:  # noqa: BLE001 - a failed post is told to the proposer by the core; the cause is logged by type
            log_event(log, "session_post_failed", level=logging.WARNING, card_id=session.card_id,
                      reason=type(exc).__name__)
            return ShowOutcome.FAILED
        message_id = sent.get("id") if isinstance(sent, dict) else None
        if not is_snowflake(message_id):
            log_event(log, "session_post_failed", level=logging.WARNING, card_id=session.card_id,
                      reason="bad_message_id")
            return ShowOutcome.FAILED
        try:
            await self._db.run(lambda c: bindings.set_session_message(c, session.id, message_id))
        except Exception as exc:  # noqa: BLE001 - with no binding the message would never end: it is deleted
            await self._post.delete_unstored(session.channel_id, message_id)
            log_event(log, "session_store_failed", level=logging.WARNING, card_id=session.card_id,
                      reason=type(exc).__name__)
            return ShowOutcome.FAILED
        return ShowOutcome.OK

    async def update(self, surface: SurfaceRef, view: Any) -> ShowOutcome:
        """Edits the stored message. The edit re-reads the state under its edit lock, so the newest change always shows
        last; the view only says what changed. A failed edit is logged by type and the stored change stands."""
        if surface.kind != "session":
            return ShowOutcome.FAILED
        try:
            await self._post.edit_session(surface.object_id)
        except Exception as exc:  # noqa: BLE001 - the stored change stands; the message keeps its last good form
            log_event(log, "session_edit_failed", level=logging.WARNING, session_id=surface.object_id,
                      **_failure_fields(exc))
            return ShowOutcome.FAILED
        return ShowOutcome.OK

    async def retire(self, surface: SurfaceRef) -> ShowOutcome:
        """Deletes the bound message. A message already gone counts as retired, and its binding is forgotten."""
        if surface.kind != "session":
            return ShowOutcome.FAILED
        found = await self._db.run(lambda c: (bindings.session_message(c, surface.object_id),
                                              sessions.get(c, surface.object_id)))
        message_id, session = found
        if message_id is None or session is None:
            return ShowOutcome.OK
        try:
            await self._post.delete_message(session.channel_id, message_id)
        except FluxerHTTPError as exc:
            if exc.status != 404:
                log_event(log, "session_retire_failed", level=logging.WARNING, session_id=session.id,
                          **_failure_fields(exc))
                return ShowOutcome.FAILED
        except Exception as exc:  # noqa: BLE001 - a refused or failed delete leaves the message and its binding
            log_event(log, "session_retire_failed", level=logging.WARNING, session_id=session.id,
                      **_failure_fields(exc))
            return ShowOutcome.FAILED
        await self._db.run(lambda c: bindings.clear_session_message_if(c, session.id, message_id))
        return ShowOutcome.OK

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        """One DM to exactly this actor with the session notice's wording. Player notices bypass the DM backoff. An admin
        notice is one plain DM with no backoff, and its failure is logged under its own event."""
        if notice.session_id is None:
            return Delivery.UNDELIVERABLE
        found = await self._db.run(lambda c: _read(c, notice.session_id))
        if found is None:
            return Delivery.UNDELIVERABLE
        session, card = found
        if notice.reason in ADMIN_NOTICES:
            return await self._notify_admin(actor, notice, session, card)
        content = await self._content(notice.reason, actor.id, session, card)
        if content is None:
            return Delivery.UNDELIVERABLE
        sent = await notify.dm_user(self._rest, actor.id, content, backoff=self._backoff,
                                    bypass=notice.reason in BYPASS_NOTICES)
        return Delivery.DELIVERED if sent is not None else Delivery.UNDELIVERABLE

    async def _notify_admin(self, actor: ActorRef, notice: Notice, session: Session, card: Card) -> Delivery:
        """The heads-up to one admin. The going count comes from the notice, as the core read it when it marked the
        heads-up sent. A failed DM is logged with the admin's id and the exception type, and the other admins still go."""
        content = text.SESSION_HEADSUP.format(card=render.escape(card.title), ts=session.starts_at,
                                              n=notice.counts.get("going", 0))
        try:
            dm = await self._rest.open_dm(actor.id)
            await self._rest.send_message(dm, content=content, allowed_mentions={"parse": []})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one admin's failed DM must not stop the other admins' DMs
            log_event(log, "session_headsup_failed", level=logging.WARNING, user_id=actor.id,
                      reason=type(exc).__name__)
            return Delivery.UNDELIVERABLE
        return Delivery.DELIVERED

    async def _content(self, reason: str, user_id: str, session: Session, card: Card) -> str | None:
        title = render.escape(card.title)
        if reason == "session_cancelled":
            return text.SESSION_CANCELLED_DM.format(card=title, ts=session.starts_at)
        if reason == "session_series_stopped":
            return text.SESSION_SERIES_STOPPED.format(card=title)
        if reason == "session_moved":
            link = await self._post.link_for(session, user_id)
            if link is None:
                return text.SESSION_MOVED_DM_NO_LINK.format(card=title, ts=session.starts_at)
            return text.SESSION_MOVED_DM.format(card=title, ts=session.starts_at, link=link)
        if reason == "session_promoted":
            link = await self._post.link_for(session, user_id)
            if link is None:
                return text.SESSION_PROMOTED_NO_LINK.format(card=title)
            return text.SESSION_PROMOTED.format(card=title, link=link)
        return None

    def _render(self, view: SessionView) -> dict[str, Any]:
        return render.session_message(
            view.card, view.session, view.counts,
            effective_location=sessions.effective_location(view.session, view.card),
            effective_seats=sessions.effective_seats(view.session, view.card),
            instance_url=self._config.instance_url, scrubbed=view.scrubbed, provisional=view.provisional)


def make_deps(*, db: Database, locks: CardLocks, chat: Any, config: Config, clock: Any,
              tickets: Tickets | None = None) -> Deps:
    """The use-case bundle for this adapter: the admins from the config, the session length, and the channel each scope
    posts in (`scope_target`, which reads no REST)."""
    return Deps(db=db, locks=locks, chat=chat,
                admins=Admins(frozenset(ActorRef(NAME, user_id) for user_id in config.admin_user_ids)),
                clock=clock, settings=SessionSettings(length_seconds=config.session_length_seconds),
                channel_for=lambda card, scope: scope_target(card, config, scope),
                tickets=Tickets() if tickets is None else tickets)
