# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The card poller: one task that keeps each live card's message in the games channel up to date.

The poller is a facade. The core's server tick (`lamppost.jobs.server_tick`) decides what each card and copy shows and
runs the card lock; `FluxerChat` (`lamppost_fluxer.chat`) renders it and sends it. The board and the run loop stay here.
Every send, edit and store for a card runs under that card's lock from `CardLocks`, which `!card archive` also takes,
so a card cannot be posted after it is archived. The poller logs event names and allowlisted fields only, never card
text, probe detail or channel names.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp

from fluxer_client.events import MessageDelete
from fluxer_client.rest import FluxerHTTPError, FluxerREST
from lamppost.domain import cards, subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.resolver import CardStatus
from lamppost.jobs.loop import next_wait, run_ticks
from lamppost.jobs.server_tick import Evaluation, ServerTick, TickSettings
from lamppost.logs import log_event
from lamppost.ports import ActorRef
from lamppost.store.db import Database
from lamppost.views import NextSession
from lamppost_fluxer import bindings, render, sessions, wake_requests
from lamppost_fluxer.chat import _DELETED_CAP, FluxerChat, clear_posted  # noqa: F401 - _DELETED_CAP is the tests' name
from lamppost_fluxer.config import Config
from lamppost_fluxer.games import GamesGuild
from lamppost_fluxer.seeding import Seeder
from lamppost_sources.registry import Sources
from lamppost_fluxer.wake import WakeRequests

if TYPE_CHECKING:
    from lamppost_fluxer.interactions import Interactions
    from lamppost_fluxer.poll_jobs import PollJobs
    from lamppost_fluxer.session_jobs import SessionJobs

log = logging.getLogger(__name__)

# The replaced boards whose delete failed and is still retried by each check. The oldest is dropped past this count.
_STALE_BOARD_CAP = 10


def _log_tick_failed(exc: Exception) -> None:
    # nothing watches the poller task: a failed tick is logged by name and the loop goes on
    log_event(log, "poller_tick_failed", level=logging.ERROR, reason=type(exc).__name__)


@dataclass(frozen=True)
class _Evaluated:
    """One card's evaluation, with the embeds it would send: the home card, its far rendering (no next-session link)
    and each local or both copy's own embed, by subscription id."""
    evaluation: Evaluation
    embed: dict[str, Any] | None
    far_embed: dict[str, Any] | None
    scope_embeds: dict[int, dict[str, Any]]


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
        # The board check. Startup arms it, so the first tick checks the board once.
        self._board_armed = True
        self._board_channel: str | None = None   # the stored board's channel, once read: a moved GAMES_CHANNEL_ID never moves it
        self._repost_due: float | None = None
        self._tick_started = float("-inf")   # the clock when the current or last tick began: no tick yet, so nothing is stale
        self._last_repost = float("-inf")
        self._stale_boards: list[tuple[str, str]] = []   # replaced boards whose delete failed, retried by each check
        self._chat = FluxerChat(db=db, rest=rest, config=config, games_guild=self._games_guild, seeder=seeder,
                                clock=clock, kick=self.kick, on_channel_post=self._arm_board_for_channel)
        self._server_tick = ServerTick(
            db=db, managers=sources.managers, probes=sources.probes, chat=self._chat, locks=locks, clock=clock,
            settings=TickSettings(poll_concurrency=config.poll_concurrency,
                                  probe_timeout_seconds=config.probe_timeout_seconds,
                                  probe_grace_seconds=config.probe_grace_seconds,
                                  schedule_refresh_seconds=config.schedule_refresh_seconds),
            admins=Admins(frozenset(ActorRef("fluxer", user_id) for user_id in config.admin_user_ids)),
            next_sessions=_core_next_sessions)

    @property
    def _to_seed(self) -> dict[int, list[Any]]:
        """Each card's queued reaction seeds: empty between publishes, and a publish that is cancelled leaves none."""
        return self._chat.pending_seeds

    @property
    def _deleted(self) -> Any:
        return self._chat.deleted

    def kick(self) -> None:
        self._kick.set()

    def set_wake(self, wake: WakeRequests) -> None:
        """Given the wake requests once, after both are built: the requests read this poller's statuses, so it comes first."""
        self._wake = wake

    def set_interactions(self, interactions: Interactions) -> None:
        """Given the interactions once, after both are built: each tick ends the play-now messages that are due."""
        self._interactions = interactions

    def set_session_jobs(self, jobs: SessionJobs) -> None:
        """Given the timed session jobs once, after both are built: each tick runs them, and their `due` shortens the wait."""
        self._session_jobs = jobs

    def set_poll_jobs(self, jobs: PollJobs) -> None:
        """Given the timed poll jobs once, after both are built: each tick runs them, and their `due` shortens the wait."""
        self._poll_jobs = jobs

    def on_games_message(self, channel_id: str) -> None:
        """Arms the board check when a message lands in the board's channel. It does not kick the loop: a kick runs a
        whole tick, and a busy channel would probe every server on every message. The check runs on the next scheduled
        tick, which `_wait_timeout` brings forward once a re-post is due."""
        if self._is_board_channel(channel_id):
            self._board_armed = True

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
        """How long the run loop waits before its next tick: the poll interval, or less when a re-post, a session job or
        a poll job is due sooner. The arithmetic is the core's `next_wait`; see it for the stale-due rules."""
        session_due = self._session_jobs.due if self._session_jobs is not None else None
        poll_due = self._poll_jobs.due if self._poll_jobs is not None else None
        return next_wait(self._clock(), self._config.poll_interval_seconds, self._tick_started,
                         (self._repost_due, session_due, poll_due, self._chat.due))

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
        await self._reconcile_board()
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

    async def _reconcile_board(self) -> None:
        """Checks the stored board message once, the way cards are checked. A message that is gone is forgotten."""
        state = await self._db.run(_board_state)
        if state.channel_id is None or state.message_id is None:
            return
        try:
            await self._rest.get_message(state.channel_id, state.message_id)
        except FluxerHTTPError as exc:
            if exc.status == 404:
                await self._forget_message(state.channel_id, state.message_id)
            else:
                log_event(log, "board_reconcile_failed", level=logging.WARNING, reason=type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - a failed lookup keeps the stored message
            log_event(log, "board_reconcile_failed", level=logging.WARNING, reason=type(exc).__name__)

    async def tick(self) -> None:
        """Keeps the cards and the board up to date. Each card is published as soon as its own evaluation ends, so one slow
        card does not hold back the others. The board is brought up to date after the cards, so a board posted here sits
        below them. When this tick's read of the stored board fails, the cards publish as they would with a board stored,
        and no new board is posted in this tick. The session jobs and then the poll jobs run last, and they run even when an
        earlier step raised: their `due` is what the wait reads, so it must be refreshed on every tick. The heads-up among them reads
        the cached statuses, so it is skipped when the card pass did not finish; it stays pending for the next tick that
        finishes it. The error is raised again afterwards, so the run loop logs it as before. A cancelled tick is not an
        Exception, so a shutdown does not start the jobs."""
        self._tick_started = self._clock()
        cards_done = False
        try:
            self._requested = await self._db.run(wake_requests.open_counts)
            await self._tick_cards()
            cards_done = True
            await self._after_tick()
        except Exception:
            # Re-raised below, once the timed jobs have run.
            await self._run_session_jobs(headsup=cards_done)
            await self._run_poll_jobs()
            raise
        await self._run_session_jobs()
        await self._run_poll_jobs()

    async def _tick_cards(self) -> None:
        """The card and board passes. Without a games channel there is no board, so only the cards are published. The
        stored board is read before the cards, so the cards know which channel the board is in."""
        channel_id = self._config.games_channel_id
        stored = None if channel_id is None else await self._read_board()
        result = await self._server_tick.run_once(self._requested)
        if channel_id is None:
            return
        await self._board_after_cards(dict(result.statuses), channel_id, may_post=stored is not None)
        await self._board_check()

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

    async def _evaluate(self, card: cards.Card) -> _Evaluated:
        """One card's evaluation with its embeds. The tick does not call this; it is the test entry point for a card's
        rendering before a publish."""
        evaluation = await self._server_tick.evaluate(card, self._requested)
        embed, far_embed, scope_embeds = await self._chat.render_evaluation(evaluation)
        return _Evaluated(evaluation, embed, far_embed, scope_embeds)

    async def _publish(self, card_id: int, evaluated: _Evaluated) -> None:
        """Publishes one evaluation under the card's lock. A cancelled publish drops the seed jobs it queued."""
        try:
            await self._server_tick.publish(evaluated.evaluation)
        except asyncio.CancelledError:
            self._chat.drop_seeds(card_id)
            raise

    async def _read_board(self) -> _BoardState | None:
        """The stored board state, read at the start of a tick. A failed read is logged and gives None: the cards then
        publish as they would with a board stored, and no new board is posted in this tick."""
        try:
            state = await self._db.run(_board_state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed read must not stop the cards of this tick
            log_event(log, "board_read_failed", level=logging.WARNING, reason=type(exc).__name__)
            return None
        self._board_channel = state.channel_id
        return state

    def _is_board_channel(self, channel_id: str) -> bool:
        """Whether a message in `channel_id` concerns the board: the stored board's channel, or the games channel when no
        board is stored (or none has been read yet)."""
        board_channel = self._board_channel if self._board_channel is not None else self._config.games_channel_id
        return channel_id == board_channel

    def _arm_board_for_channel(self, channel_id: str) -> None:
        """A card posted in the board's channel arms the board check: the next check looks at the newest message."""
        if self._is_board_channel(channel_id):
            self._board_armed = True

    async def _board_check(self) -> None:
        """Runs at the end of each games-channel tick. A check is armed by a post in the board's channel, by a message
        there, and by startup. An armed check reads the newest message; when that isn't the board, a re-post is due
        `BOARD_REPOST_MIN_INTERVAL_SECONDS` after the last one, and a re-post already due is not moved. Once due, the
        re-post goes ahead. Each check also retries the deletes of replaced boards that failed."""
        now = self._clock()
        await self._retry_stale_deletes()
        if self._board_armed:
            self._board_armed = False
            state = await self._read_board()
            if state is None:
                self._board_armed = True          # the read failed: the next tick checks again
                return
            if state.message_id is None or state.channel_id is None:
                return                             # no board stored: the board post arms the next check
            try:
                newest = await self._rest.get_messages(state.channel_id, limit=1)
            except (FluxerHTTPError, aiohttp.ClientError, TimeoutError) as exc:
                log_event(log, "board_check_failed", level=logging.WARNING, channel_id=state.channel_id,
                          reason=type(exc).__name__)
                self._board_armed = True
                return
            if newest and str(newest[0].get("id")) != state.message_id and self._repost_due is None:
                self._repost_due = max(now, self._last_repost + self._config.board_repost_min_interval_seconds)
        if self._repost_due is not None and now >= self._repost_due:
            self._repost_due = None
            self._last_repost = now
            try:
                await self._board_repost()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the re-post is retried by the next check, never lost
                log_event(log, "board_repost_failed", level=logging.WARNING, reason=type(exc).__name__)
                self._board_armed = True          # the next tick checks again; the debounce still holds

    async def _board_repost(self) -> None:
        """Posts the board again in its channel, then deletes the one it replaces. The new board is stored before the old
        one goes, so a failed delete leaves the old message to be retried, never a second stored board."""
        state = await self._read_board()
        if state is None or state.message_id is None or state.channel_id is None:
            return
        live = await self._db.run(lambda c: cards.list_cards(c, "live"))
        statuses = self._server_tick.statuses
        entries = [(card, statuses[card.id]) for card in live if card.id in statuses]
        payload = await self._board_payload(entries, state.channel_id)
        old_id = state.message_id
        await self._board_post(state.channel_id, payload)
        if not await self._delete_old_board(state.channel_id, old_id):
            self._keep_stale_board(state.channel_id, old_id)

    def _keep_stale_board(self, channel_id: str, message_id: str) -> None:
        """Keeps a replaced board whose delete failed for the next check to retry. The list is capped: past
        `_STALE_BOARD_CAP` the oldest entry is dropped and logged."""
        self._stale_boards.append((channel_id, message_id))
        while len(self._stale_boards) > _STALE_BOARD_CAP:
            dropped_channel, _ = self._stale_boards.pop(0)
            log_event(log, "board_stale_dropped", level=logging.WARNING, channel_id=dropped_channel)

    async def _retry_stale_deletes(self) -> None:
        for channel_id, message_id in list(self._stale_boards):
            if await self._delete_old_board(channel_id, message_id):
                self._stale_boards.remove((channel_id, message_id))

    async def _delete_old_board(self, channel_id: str, message_id: str) -> bool:
        """Deletes a board message the poller replaced. The replacement is stored before this runs, so the old id matches
        no stored row and its delete event clears nothing and causes no post. Remembering the id before the delete is a
        backstop: it applies only if the event lands while the old id is still stored. A 404 means it is gone already. A
        403 is refused by Fluxer, and a retry gets the same answer, so it is logged once here and not kept. Returns
        whether no further attempt is needed: the message is gone, or it was refused."""
        self._chat.remember_deleted(channel_id, message_id)
        try:
            await self._rest.delete_message(channel_id, message_id)
        except asyncio.CancelledError:
            raise
        except FluxerHTTPError as exc:
            if exc.status == 404:
                return True
            if exc.status == 403:
                log_event(log, "board_old_delete_refused", level=logging.WARNING, channel_id=channel_id,
                          reason=type(exc).__name__)
                return True
            log_event(log, "board_old_delete_failed", level=logging.WARNING, reason=type(exc).__name__)
            return False
        except Exception as exc:  # noqa: BLE001 - kept for the next check, which retries it
            log_event(log, "board_old_delete_failed", level=logging.WARNING, reason=type(exc).__name__)
            return False
        return True

    async def _board_after_cards(self, statuses: dict[int, CardStatus | None], games_channel_id: str, *,
                                 may_post: bool) -> None:
        """Brings the board up to date with the cards as they are now: posts it if none is stored, and edits it when its
        content changed. A stored board stays in the channel it was posted in, so its edits go there, whatever
        GAMES_CHANNEL_ID is now. Cards that were not evaluated this tick are left off until the next tick. `may_post` is
        False when this tick's read of the stored board failed: then no new board is posted, though an edit of a stored
        board still goes ahead."""
        try:
            live = await self._db.run(lambda c: cards.list_cards(c, "live"))
            state = await self._db.run(_board_state)
            if state.message_id is None and not may_post:
                # This tick's first read failed, so this tick posts no board. The next tick reads again and posts one.
                log_event(log, "board_post_deferred", level=logging.WARNING)
                return
            entries = [(card, statuses[card.id]) for card in live if card.id in statuses]
            channel_id = state.channel_id if state.channel_id is not None else games_channel_id
            payload = await self._board_payload(entries, channel_id)
            rendered = render.rendered_hash(payload)
            if state.message_id is None:
                await self._board_post(channel_id, payload)
            elif rendered != state.content_hash:
                assert state.message_id is not None
                await self._board_edit(channel_id, state.message_id, payload, rendered)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed board edit must not stop the poller; the next tick retries
            log_event(log, "board_sync_failed", level=logging.WARNING, reason=type(exc).__name__)

    async def _board_payload(self, entries: list[tuple[cards.Card, CardStatus | None]],
                             channel_id: str) -> dict[str, Any]:
        # Until a lookup answers, the board's links are plain text.
        guild_id = await self._games_guild.get(channel_id)
        messages = await self._db.run(lambda c: _card_messages(c, [card for card, _ in entries]))
        return render.board_message(entries, games_channel_id=channel_id, games_guild_id=guild_id,
                                    instance_url=self._config.instance_url, requested=self._requested,
                                    messages=messages)

    async def _board_post(self, channel_id: str, payload: dict[str, Any]) -> None:
        sent = await self._rest.send_message(channel_id, embeds=payload["embeds"],
                                             allowed_mentions=payload["allowed_mentions"])
        message_id = sent["id"]
        self._board_channel = channel_id
        self._board_armed = True                # the new board is checked too: a message below it is noticed
        rendered = render.rendered_hash(payload)
        await self._db.run(lambda c: bindings.set_board_message(c, channel_id, message_id, rendered))
        if await self._chat.undo_if_deleted(channel_id, message_id):
            return  # deleted before its id was stored: forgotten, so it is posted again
        log_event(log, "board_posted")

    async def _board_edit(self, channel_id: str, message_id: str, payload: dict[str, Any], rendered: str) -> None:
        try:
            await self._rest.edit_message(channel_id, message_id, embeds=payload["embeds"],
                                          allowed_mentions=payload["allowed_mentions"])
        except FluxerHTTPError as exc:
            if exc.status != 404:
                raise
            log_event(log, "board_message_recreated")
            await self._board_post(channel_id, payload)
            return
        # Conditional, as for cards: a message deleted during the edit is not written back.
        await self._db.run(lambda c: bindings.set_board_hash_if(c, channel_id, message_id, rendered))

    async def _forget_message(self, channel_id: str, message_id: str) -> None:
        await self._db.run(lambda c: clear_posted(c, channel_id, message_id))


def _core_next_sessions(conn: Any, card: cards.Card, now: int
                        ) -> tuple[NextSession | None, dict[int, NextSession | None]]:
    """The card's home next session and each local or both subscription's next session, read in one go. A local copy
    shows its own sessions only; a both copy shows the sooner of its own and the home session."""
    near = _core_view(conn, card, sessions.next_for_card(conn, card.id, now))
    scopes = {sub.id: _core_view(conn, card, _scope_session(conn, card, sub, now))
              for sub in subscriptions.list_scopes(conn, card.id)}
    return near, scopes


def _scope_session(conn: Any, card: cards.Card, sub: subscriptions.Subscription, now: int) -> Any:
    own = sessions.next_for_scope(conn, card.id, sub.id, now)
    if sub.mode != "both":
        return own
    home = sessions.next_for_card(conn, card.id, now)
    if home is None:
        return own
    if own is not None and (own.starts_at, own.id) < (home.starts_at, home.id):
        return own
    return home


def _core_view(conn: Any, card: cards.Card, session: Any) -> NextSession | None:
    if session is None:
        return None
    return NextSession(session_id=session.id, starts_at=session.starts_at,
                       going=sessions.counts_of(conn, session.id).going,
                       has_location=sessions.effective_location(session, card) is not None)


@dataclass(frozen=True)
class _BoardState:
    """The stored board as the poller reads it. Every field is None when no board is stored."""
    channel_id: str | None
    message_id: str | None
    content_hash: str | None


def _board_state(conn: Any) -> _BoardState:
    found = bindings.board_message(conn)
    if found is None:
        return _BoardState(None, None, None)
    return _BoardState(found.channel_id, found.message_id, found.content_hash)


def _card_messages(conn: Any, listed: Sequence[cards.Card]) -> dict[int, bindings.CardMessage]:
    """Where each listed card's message is posted. A card with no message has no entry."""
    messages: dict[int, bindings.CardMessage] = {}
    for card in listed:
        posted = bindings.card_message(conn, card.id)
        if posted is not None:
            messages[card.id] = posted
    return messages


def _reconcile_failed(card_id: int, exc: Exception) -> None:
    log_event(log, "card_reconcile_failed", level=logging.WARNING, card_id=card_id, reason=type(exc).__name__)


def _reconcile_copy_failed(card_id: int, channel_id: str, exc: Exception) -> None:
    log_event(log, "subscription_reconcile_failed", level=logging.WARNING, card_id=card_id, channel_id=channel_id,
              reason=type(exc).__name__)
