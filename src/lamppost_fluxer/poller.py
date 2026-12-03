# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The card poller: one task that keeps each live card's message in the games channel up to date.

The poller is a facade. The core's server tick (`lamppost.jobs.server_tick`) decides what each card and copy shows, and
the summary board, and runs the card lock; `FluxerChat` (`lamppost_fluxer.chat`) renders it, sends it and keeps the
board's check and repost. The run loop, the session jobs and the poll jobs stay here.
Every send, edit and store for a card runs under that card's lock from `CardLocks`, which `!card archive` also takes,
so a card cannot be posted after it is archived. The poller logs event names and allowlisted fields only, never card
text, probe detail or channel names.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fluxer_client.events import MessageDelete
from fluxer_client.rest import FluxerHTTPError, FluxerREST
from lamppost.domain import cards, subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.resolver import CardStatus
from lamppost.jobs.loop import next_wait, run_ticks
from lamppost.jobs.server_tick import ServerTick, TickSettings
from lamppost.jobs.stats_jobs import StatsSweep, WeeklyReportJob
from lamppost.logs import log_event
from lamppost.store.db import Database
from lamppost.domain import wake_requests
from lamppost_fluxer import bindings, notify
from lamppost.domain import sessions
from lamppost_fluxer.chat import _DELETED_CAP, FluxerChat, _board_state, clear_posted  # noqa: F401 - the tests' names
from lamppost_fluxer.config import Config
from lamppost_fluxer.session_chat import SessionChat
from lamppost_fluxer.games import GamesGuild
from lamppost_fluxer.seeding import Seeder
from lamppost_sources.registry import Sources
from lamppost_fluxer.wake import WakeRequests

if TYPE_CHECKING:
    from lamppost_fluxer.interactions import Interactions
    from lamppost_fluxer.poll_jobs import PollJobs
    from lamppost_fluxer.session_jobs import SessionJobs

log = logging.getLogger(__name__)


def _log_tick_failed(exc: Exception) -> None:
    # nothing watches the poller task: a failed tick is logged by name and the loop goes on
    log_event(log, "poller_tick_failed", level=logging.ERROR, reason=type(exc).__name__)


class Poller:
    def __init__(self, *, db: Database, rest: FluxerREST, sources: Sources, config: Config, locks: CardLocks,
                 clock: Callable[[], float] = time.time, games_guild: GamesGuild | None = None,
                 seeder: Seeder | None = None) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._clock = clock
        self._kick = asyncio.Event()
        self._games_guild = games_guild if games_guild is not None else GamesGuild(rest, config)
        self._requested: dict[int, int] = {}                 # each card's open wake request count, read per tick
        self._wake: WakeRequests | None = None               # set by set_wake, before the loop starts
        self._interactions: Interactions | None = None       # set by set_interactions, before the loop starts
        self._session_jobs: SessionJobs | None = None        # set by set_session_jobs, before the loop starts
        self._poll_jobs: PollJobs | None = None              # set by set_poll_jobs, before the loop starts
        self._stats_sweep: StatsSweep | None = None          # set by set_stats_sweep, before the loop starts
        self._weekly_report: WeeklyReportJob | None = None   # set by set_weekly_report, before the loop starts
        self._tick_started = float("-inf")   # the clock when the current or last tick began: no tick yet, so nothing is stale
        self._chat = FluxerChat(db=db, rest=rest, config=config, games_guild=self._games_guild, seeder=seeder,
                                clock=clock, kick=self.kick)
        self._server_tick = ServerTick(
            db=db, managers=sources.managers, probes=sources.probes, chat=self._chat, locks=locks, clock=clock,
            settings=TickSettings(poll_concurrency=config.poll_concurrency,
                                  probe_timeout_seconds=config.probe_timeout_seconds,
                                  probe_grace_seconds=config.probe_grace_seconds,
                                  schedule_refresh_seconds=config.schedule_refresh_seconds),
            admins=Admins(frozenset(notify.actor_of(user_id) for user_id in config.admin_user_ids)),
            next_sessions=sessions.tick_views, board_enabled=config.games_channel_id is not None)

    @property
    def _deleted(self) -> Any:
        return self._chat.deleted

    # The board's check state. The chat owns it; these names let the tests read and set it.

    @property
    def _board_armed(self) -> bool:
        return self._chat.board_armed

    @_board_armed.setter
    def _board_armed(self, value: bool) -> None:
        self._chat.board_armed = value

    @property
    def _repost_due(self) -> float | None:
        return self._chat.repost_due

    @_repost_due.setter
    def _repost_due(self, value: float | None) -> None:
        self._chat.repost_due = value

    @property
    def _stale_boards(self) -> list[tuple[str, str]]:
        return self._chat.stale_boards

    def kick(self) -> None:
        self._kick.set()

    @property
    def chat(self) -> FluxerChat:
        """The chat adapter the server tick posts through. The session use cases take it too."""
        return self._chat

    def set_session_chat(self, sessions: SessionChat) -> None:
        """Hands the session surfaces to the chat adapter, before the loop starts."""
        self._chat.set_sessions(sessions)

    def set_wake(self, wake: WakeRequests) -> None:
        """Given the wake requests once, after both are built: the requests read this poller's statuses, so it comes first."""
        self._wake = wake

    def set_interactions(self, interactions: Interactions) -> None:
        """Given the interactions once, after both are built: each tick ends the play-now messages that are due."""
        self._interactions = interactions

    def set_session_jobs(self, jobs: SessionJobs) -> None:
        """Given the timed session jobs once, after both are built: each tick runs them, and their `due` shortens the wait."""
        self._session_jobs = jobs

    def set_stats_sweep(self, sweep: StatsSweep) -> None:
        """Given the stats sweep once, after the server tick is built: each tick runs it right after the server tick, so
        this tick's samples are swept, and its `due` shortens the wait."""
        self._stats_sweep = sweep

    def set_weekly_report(self, job: WeeklyReportJob) -> None:
        """Given the weekly report job once, after the sweep is built: each tick runs it right after the sweep, so it reads
        the buckets just folded, and its `due` shortens the wait."""
        self._weekly_report = job

    def set_poll_jobs(self, jobs: PollJobs) -> None:
        """Given the timed poll jobs once, after both are built: each tick runs them, and their `due` shortens the wait."""
        self._poll_jobs = jobs

    def on_games_message(self, channel_id: str) -> None:
        """Arms the board check when a message lands in the board's channel. It does not kick the loop: a kick runs a
        whole tick, and a busy channel would probe every server on every message. The check runs on the next scheduled
        tick, which `_wait_timeout` brings forward once a re-post is due."""
        self._chat.on_games_message(channel_id)

    def status_of(self, card_id: int) -> CardStatus | None:
        """The card's status at its last evaluation, or None when it has none (never evaluated, or its evaluation failed)."""
        return self._server_tick.status_of(card_id)

    async def on_message_delete(self, event: MessageDelete) -> None:
        # Remembered before the transaction, so a store that commits after this point still sees the deletion.
        self._chat.remember_deleted(event.channel_id, event.message_id)
        # One compare-and-clear transaction: a message the poller has just recreated is never wiped.
        if await self._db.run(lambda c: clear_posted(c, event.channel_id, event.message_id)):
            self.kick()

    async def run(self) -> None:
        log_event(log, "poller_started")
        try:
            await self.reconcile()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must still start when the startup pass fails
            log_event(log, "poller_reconcile_failed", level=logging.ERROR, reason=type(exc).__name__)
        await run_ticks(tick=self.tick, kick=self._kick, wait_timeout=self._wait_timeout,
                        on_tick_error=_log_tick_failed)

    def _wait_timeout(self) -> float:
        """How long the run loop waits before its next tick: the poll interval, or less when a re-post, a session job, a
        poll job or a stats bucket close is due sooner. The arithmetic is the core's `next_wait`; see it for the stale-due rules."""
        session_due = self._session_jobs.due if self._session_jobs is not None else None
        poll_due = self._poll_jobs.due if self._poll_jobs is not None else None
        sweep_due = self._stats_sweep.due if self._stats_sweep is not None else None
        report_due = self._weekly_report.due if self._weekly_report is not None else None
        return next_wait(self._clock(), self._config.poll_interval_seconds, self._tick_started,
                         (self._chat.due, session_due, poll_due, sweep_due, report_due))

    async def reconcile(self) -> None:
        """Checks each stored message once. A message that is gone is forgotten, so the next tick posts a new one."""
        live = await self._db.run(lambda c: cards.list_cards(c, "live"))
        for card in live:
            posted = await self._db.run(lambda c, card_id=card.id: bindings.card_message(c, card_id))
            if posted is None:
                continue
            try:
                message = await self._rest.get_message(posted.channel_id, posted.message_id)
            except FluxerHTTPError as exc:
                if exc.status == 404:
                    await self._forget_message(posted.channel_id, posted.message_id)
                else:
                    _reconcile_failed(card.id, exc)
            except Exception as exc:  # noqa: BLE001 - a failed lookup leaves this card alone; the others still run
                _reconcile_failed(card.id, exc)
            else:
                await self._chat.seed_surface(card, posted.channel_id, posted.message_id, "card", None, message)
        for card in live:
            for sub in await self._subscriptions_of(card.id):
                copy = await self._db.run(lambda c, sub_id=sub.id: bindings.copy_message(c, sub_id))
                if copy is not None:
                    await self._reconcile_copy(card, sub, copy.message_id)
        await self._chat.reconcile_board()
        if self._interactions is not None:
            try:
                await self._interactions.reconcile_sessions()
            except Exception as exc:  # noqa: BLE001 - a session repair never stops the poller; the next start retries
                log_event(log, "session_reconcile_failed", level=logging.WARNING, reason=type(exc).__name__)

    async def _reconcile_copy(self, card: cards.Card, sub: subscriptions.Subscription, message_id: str) -> None:
        """Checks one stored copy, the way the card's message is checked, and seeds the reactions it is missing. A copy
        that is gone is forgotten."""
        try:
            message = await self._rest.get_message(sub.channel_id, message_id)
        except FluxerHTTPError as exc:
            if exc.status == 404:
                await self._forget_message(sub.channel_id, message_id)
            else:
                _reconcile_copy_failed(card.id, sub.channel_id, exc)
        except Exception as exc:  # noqa: BLE001 - a failed lookup keeps the stored copy
            _reconcile_copy_failed(card.id, sub.channel_id, exc)
        else:
            await self._chat.seed_surface(card, sub.channel_id, message_id, "copy", sub.guild_id, message)

    async def _subscriptions_of(self, card_id: int) -> list[subscriptions.Subscription]:
        return await self._db.run(lambda c: subscriptions.list_for_card(c, card_id))

    async def tick(self) -> None:
        """Keeps the cards and the board up to date. The core's server tick publishes each card as soon as its own
        evaluation ends, and brings the board up to date after the cards, so a board posted here sits below them. The
        session jobs and then the poll jobs run last, and they run even when an earlier step raised: their `due` is what
        the wait reads, so it must be refreshed on every tick. The heads-up among them reads the cached statuses, so it is
        skipped when the card pass did not finish; it stays pending for the next tick that finishes it. The error is raised
        again afterwards, so the run loop logs it as before. A cancelled tick is not an Exception, so a shutdown does not
        start the jobs."""
        self._tick_started = self._clock()
        cards_done = False
        try:
            self._requested = await self._db.run(wake_requests.open_counts)
            await self._server_tick.run_once(self._requested)
            if self._stats_sweep is not None:
                await self._stats_sweep.run()   # after the tick, so this tick's samples are swept; it never raises
            if self._weekly_report is not None:
                await self._weekly_report.run()   # after the sweep, so the report reads the buckets just folded
            cards_done = True
            await self._after_tick()
        except Exception:
            # Re-raised below, once the timed jobs have run.
            await self._run_session_jobs(headsup=cards_done)
            await self._run_poll_jobs()
            raise
        await self._run_session_jobs()
        await self._run_poll_jobs()

    async def _after_tick(self) -> None:
        """The passes that run on every tick, with or without a games channel. A request that is ready or expired closes
        here. Closing kicks the poller, so the next loop renders the card without the suffix. Play-now messages that are
        due end here too (AC4.10), so they expire without a games channel as well. `tick` runs the session jobs after
        these."""
        if self._wake is not None:
            await self._wake.close_due()
        if self._interactions is not None:
            await self._interactions.expire_play_now()

    async def _run_session_jobs(self, *, headsup: bool = True) -> None:
        """Runs the timed session jobs. `SessionJobs.run` never raises, and this guard keeps it that way for the poller:
        a failure here must not replace the tick's own error or stop the run loop. `headsup` is passed on: False skips
        the heads-up on a tick whose card pass did not finish."""
        if self._session_jobs is None:
            return
        try:
            await self._session_jobs.run(headsup=headsup)
        except Exception as exc:  # noqa: BLE001 - logged; the run loop goes on
            log_event(log, "session_job_failed", level=logging.ERROR, kind="run", reason=type(exc).__name__)

    async def _run_poll_jobs(self) -> None:
        """Runs the timed poll jobs. `PollJobs.run` never raises, and this guard keeps it that way for the poller, as it does
        for the session jobs: a failure here must not replace the tick's own error or stop the run loop."""
        if self._poll_jobs is None:
            return
        try:
            await self._poll_jobs.run()
        except Exception as exc:  # noqa: BLE001 - logged; the run loop goes on
            log_event(log, "poll_job_failed", level=logging.ERROR, kind="run", reason=type(exc).__name__)

    async def _delete_old_board(self, channel_id: str, message_id: str) -> bool:
        """Deletes a replaced board message. The chat owns the delete; this name is the tests' entry point."""
        return await self._chat.delete_old_board(channel_id, message_id)

    async def _forget_message(self, channel_id: str, message_id: str) -> None:
        await self._db.run(lambda c: clear_posted(c, channel_id, message_id))


def _reconcile_failed(card_id: int, exc: Exception) -> None:
    log_event(log, "card_reconcile_failed", level=logging.WARNING, card_id=card_id, reason=type(exc).__name__)


def _reconcile_copy_failed(card_id: int, channel_id: str, exc: Exception) -> None:
    log_event(log, "subscription_reconcile_failed", level=logging.WARNING, card_id=card_id, channel_id=channel_id,
              reason=type(exc).__name__)
