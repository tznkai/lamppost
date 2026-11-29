# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer facade of the timed session jobs. The jobs themselves are the core's `lamppost.jobs.session_jobs`. This
module runs the adapter's draft expiry first, then the core pass, and does the Fluxer follow-up for each session the core
ends or shows: the reaction seeds, the footer edit and the mirrors of a new occurrence, and a poller kick."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from fluxer_client.rest import FluxerREST
from lamppost.domain import sessions
from lamppost.jobs.session_jobs import SessionJobs as CoreSessionJobs
from lamppost.domain.locks import CardLocks
from lamppost.domain.resolver import CardStatus
from lamppost.logs import log_event
from lamppost.store.db import Database
from lamppost_fluxer import bindings
from lamppost_fluxer.config import Config
from lamppost_fluxer.dm_backoff import DmBackoff
from lamppost_fluxer.session_chat import SessionChat, make_deps
from lamppost_fluxer.session_flow import SessionFlow
from lamppost_fluxer.session_post import SessionPost

log = logging.getLogger(__name__)


class SessionJobs:
    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, locks: CardLocks, session_post: SessionPost,
                 session_flow: SessionFlow, status_of: Callable[[int], CardStatus | None],
                 clock: Callable[[], float] = time.time, kick: Callable[[], None] = lambda: None,
                 backoff: DmBackoff | None = None) -> None:
        self._db = db
        self._post = session_post
        self._flow = session_flow
        self._kick = kick
        chat = SessionChat(db=db, rest=rest, config=config, session_post=session_post, backoff=backoff)
        deps = make_deps(db=db, locks=locks, chat=chat, config=config, clock=clock)
        self._core = CoreSessionJobs(deps=deps, zone=config.session_time_zone, status_of=status_of,
                                     extra_due=lambda: self._flow.next_expiry(), shown=self._after_step)

    @property
    def due(self) -> float | None:
        """The soonest time anything is still to happen: the poller's wait ends there and never passes it."""
        return self._core.due

    async def run(self, *, headsup: bool = True) -> None:
        """Expires the drafts, then runs the core pass. A failing draft expiry is logged and the core pass still runs."""
        try:
            await self._flow.expire_drafts()
        except Exception as exc:  # noqa: BLE001 - one failed job never stops the others or the poller
            log_event(log, "session_job_failed", level=logging.WARNING, kind="expire_drafts",
                      reason=type(exc).__name__)
        await self._core.run(headsup=headsup)

    async def _after_step(self, step: str, session_id: int) -> None:
        """After the core ends or shows a session, with no card lock held: an ended session needs only a poller kick (the
        core has already edited its message); a new occurrence is seeded, edited, mirrored and then kicked."""
        if step == "recur":
            await self._after_post(session_id)
        self._kick()

    async def _after_post(self, session_id: int) -> None:
        """The three RSVP reactions on the new occurrence, the footer edit, then its mirrors."""
        found = await self._db.run(lambda c: (sessions.get(c, session_id), bindings.session_message(c, session_id)))
        session, message_id = found
        if session is None or message_id is None:
            return
        try:
            await self._post.seed_session(session.channel_id, message_id)
        except Exception as exc:  # noqa: BLE001 - a missing seed is logged; users can still react
            log_event(log, "session_seed_failed", level=logging.WARNING, session_id=session_id,
                      reason=type(exc).__name__)
        try:
            await self._post.edit_session(session_id)
        except Exception as exc:  # noqa: BLE001 - the message keeps the provisional form until a later edit
            log_event(log, "session_edit_failed", level=logging.WARNING, session_id=session_id,
                      reason=type(exc).__name__)
        # The edit above only edits mirrors already stored, so this call posts the new occurrence's mirrors.
        await self._post.sync_mirrors(session_id)
        log_event(log, "session_recurred", session_id=session_id, card_id=session.card_id)
