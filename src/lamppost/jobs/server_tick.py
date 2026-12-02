# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The server card tick: evaluates each live server, then publishes its home card and each active copy through the
chat port, under the card's lock. The core decides what is shown; the adapter renders it and remembers its messages.

Imports no adapter. Everything a chat needs arrives as a view or a notice.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from lamppost.domain import cards, subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.resolver import CardStatus, resolve
from lamppost.logs import log_event
from lamppost.ports import (
    ChatAdapter,
    HostManager,
    Notice,
    PowerAction,
    PowerState,
    Probe,
    ProbeFailed,
    ProbeResult,
    ShowOutcome,
    SurfaceRef,
)
from lamppost.stats.samples import classify, write_sample
from lamppost.stats.timeline import Sample
from lamppost.store.db import Database
from lamppost.views import Board, BoardEntry, NextSession, ServerCard

log = logging.getLogger(__name__)

# (card, scope) -> (the card's home next session, {scope subscription id: its next session}). Supplied by the adapter,
# which reads its sessions; the core only passes the results on.
NextSessions = Callable[[Any, cards.Card, int], tuple[NextSession | None, Mapping[int, NextSession | None]]]


@dataclass(frozen=True)
class TickSettings:
    poll_concurrency: int
    probe_timeout_seconds: float
    probe_grace_seconds: int
    schedule_refresh_seconds: float


@dataclass(frozen=True)
class Evaluation:
    """One card's decision for this tick. `card_view` is None when the evaluation failed: such a card is not published.
    `scopes` holds each local or both subscription's view, keyed by subscription id."""

    card: cards.Card
    status: CardStatus | None
    card_view: ServerCard | None
    scopes: Mapping[int, ServerCard] = field(default_factory=dict)
    sample: Sample | None = None  # the player sample this evaluation gives, written outside the card lock


@dataclass(frozen=True)
class TickResult:
    statuses: Mapping[int, CardStatus | None]


@dataclass
class _ScheduleCache:
    ref: cards.ManagerRef
    fetched_at: float
    action: PowerAction | None  # None also when the fetch failed: the Next line is then hidden


class ServerTick:
    def __init__(self, *, db: Database, managers: Mapping[str, HostManager], probes: Mapping[str, Probe],
                 chat: ChatAdapter, locks: CardLocks, clock: Callable[[], float], settings: TickSettings,
                 admins: Admins, next_sessions: NextSessions, board_enabled: bool = False) -> None:
        self._db = db
        self._managers = managers
        self._probes = probes
        self._chat = chat
        self._locks = locks
        self._clock = clock
        self._settings = settings
        self._admins = admins
        self._next_sessions = next_sessions
        self._board_enabled = board_enabled  # whether the chat has a summary board: an adapter fact, set by the caller
        self._schedules: dict[int, _ScheduleCache] = {}
        self._statuses: dict[int, CardStatus | None] = {}  # each card's latest evaluated status

    @property
    def statuses(self) -> Mapping[int, CardStatus | None]:
        return self._statuses

    def status_of(self, card_id: int) -> CardStatus | None:
        """The card's status at its last evaluation, or None when it has none (never evaluated, or its evaluation failed)."""
        return self._statuses.get(card_id)

    async def run_once(self, requested: Mapping[int, int]) -> TickResult:
        """One tick over the live servers. `requested` is each card's open wake request count, read by the caller."""
        live = await self._db.run(lambda c: cards.list_cards(c, "live"))
        self._forget_cards_not_in({card.id for card in live})
        await self._chat.before_tick(live)
        live = await self._db.run(lambda c: cards.list_cards(c, "live"))
        sem = asyncio.Semaphore(self._settings.poll_concurrency)
        results = await asyncio.gather(*(self._evaluate_and_publish(card, sem, requested) for card in live))
        statuses = {evaluation.card.id: evaluation.status for evaluation in results}
        if self._board_enabled:
            await self._publish_board(statuses, requested)
        return TickResult(statuses)

    async def _publish_board(self, statuses: Mapping[int, CardStatus | None], requested: Mapping[int, int]) -> None:
        """The summary board, after the cards: the live cards in board order, each with the status its evaluation gave.
        A card that was not evaluated this tick is left off until the next tick. A failed read is logged and the board is
        not updated this tick."""
        try:
            live = await self._db.run(lambda c: cards.list_cards(c, "live"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed read must not stop the tick; the next tick retries
            log_event(log, "board_sync_failed", level=logging.WARNING, reason=type(exc).__name__)
            return
        entries = tuple(BoardEntry(card, statuses[card.id]) for card in live if card.id in statuses)
        await self._chat.update(BOARD, Board(entries=entries, requested=requested, as_of=int(self._clock())))

    async def evaluate(self, card: cards.Card, requested: Mapping[int, int]) -> Evaluation:
        """One card's decision: its power state, probe and next session, with the probe-alert DMs sent here."""
        now = int(self._clock())
        now_dt = datetime.fromtimestamp(now, UTC)
        power: PowerState | None = None
        action: PowerAction | None = None
        if card.manager is not None:
            power, action = await self._manager_state(card.id, card.manager, now_dt)
        probe_result: ProbeResult | ProbeFailed | None = None
        if card.probe is not None and (card.manager is None or power is PowerState.RUNNING):
            probe_result = await self._probe(card.probe)
        res = resolve(
            has_manager=card.manager is not None,
            power=power,
            has_probe=card.probe is not None,
            probe=probe_result,
            failing_since=card.runtime.probe_failing_since,
            alert_sent=card.runtime.probe_alert_sent,
            now=now,
            grace=self._settings.probe_grace_seconds,
        )
        self._statuses[card.id] = res.status
        if (res.failing_since, res.alert_sent) != (card.runtime.probe_failing_since, card.runtime.probe_alert_sent):
            # Saved before the DM goes out: a crash or a failed DM can never send the alert a second time.
            await self._db.run(lambda c: cards.set_probe_tracking(c, card.id, res.failing_since, res.alert_sent))
        if res.alert_now:
            await self._alert(card)
        near, scope_next = await self._db.run(lambda c: self._next_sessions(c, card, now))
        requested_count = requested.get(card.id, 0)
        home = ServerCard(card=card, status=res.status, next_action=action, requested=requested_count,
                          next_session=near, scope_sub_id=None, as_of=now)
        scopes = {sub_id: ServerCard(card=card, status=res.status, next_action=action, requested=requested_count,
                                     next_session=view, scope_sub_id=sub_id, as_of=now)
                  for sub_id, view in scope_next.items()}
        sample = classify(card, power, probe_result, raised=False, ts=now)
        return Evaluation(card, res.status, home, scopes, sample)

    async def publish(self, evaluation: Evaluation) -> None:
        """Brings the card's home surface and each active copy up to date, under the card's lock. The seeds the
        chat queued are flushed by `after_publish`, after the lock is released."""
        card_id = evaluation.card.id
        try:
            async with self._locks.get(card_id):
                fresh = await self._db.run(lambda c: cards.get_by_id(c, card_id))
                if fresh is not None and fresh.state == "live" and evaluation.card_view is not None:
                    await self._publish_live(fresh, evaluation.card_view, evaluation.scopes)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._chat.after_publish(card_id)
            raise
        await self._chat.after_publish(card_id)

    async def _evaluate_and_publish(self, card: cards.Card, sem: asyncio.Semaphore,
                                    requested: Mapping[int, int]) -> Evaluation:
        evaluation = await self._evaluate_guarded(card, sem, requested)
        await self._record_sample(evaluation)
        if evaluation.card_view is not None:
            await self._publish_guarded(evaluation, sem)
        return evaluation

    async def _record_sample(self, evaluation: Evaluation) -> None:
        """Writes the evaluation's sample in its own transaction, outside the card lock. A failed write is logged by card
        id only and never stops the card from being published."""
        sample = evaluation.sample
        if sample is None:
            return
        card_id = evaluation.card.id
        try:
            await self._db.run(lambda c: write_sample(c, card_id, sample))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a sample is statistics; it must never block the card
            log_event(log, "stat_sample_failed", level=logging.WARNING, card_id=card_id)

    async def _evaluate_guarded(self, card: cards.Card, sem: asyncio.Semaphore,
                                requested: Mapping[int, int]) -> Evaluation:
        """A failure is logged and gives an evaluation with no home view, so the card is not published. Its sample is a
        failed one, when the card has a probe."""
        async with sem:
            try:
                return await self.evaluate(card, requested)
            except Exception as exc:  # noqa: BLE001 - one card's failure must not stop the other cards
                log_event(log, "card_poll_failed", level=logging.WARNING, card_id=card.id,
                          reason=type(exc).__name__)
                self._statuses[card.id] = None
                return Evaluation(card, None, None,
                                  sample=classify(card, None, None, raised=True, ts=int(self._clock())))

    async def _publish_guarded(self, evaluation: Evaluation, sem: asyncio.Semaphore) -> None:
        async with sem:
            try:
                await self.publish(evaluation)
            except Exception as exc:  # noqa: BLE001 - one card's failure must not stop the other cards
                log_event(log, "card_poll_failed", level=logging.WARNING, card_id=evaluation.card.id,
                          reason=type(exc).__name__)

    async def _publish_live(self, fresh: cards.Card, home: ServerCard, scopes: Mapping[int, ServerCard]) -> None:
        """Under the card's lock: the home surface, then each active copy in the order the channels were added. A copy
        that Fluxer refuses or whose channel is gone is paused, and each admin is told once."""
        await self._chat.update(server_surface(fresh.id), home)
        for sub in await self._db.run(lambda c: subscriptions.list_active(c, fresh.id)):
            view = scopes[sub.id] if sub.is_scope and sub.id in scopes else home
            outcome = await self._chat.update(SurfaceRef("copy", fresh.id, scope_sub_id=sub.id), view)
            if outcome is ShowOutcome.FORBIDDEN:
                await self._pause(fresh.id, sub, "copy_paused")
            elif outcome is ShowOutcome.GONE:
                await self._pause(fresh.id, sub, "copy_channel_gone")

    async def _pause(self, card_id: int, sub: subscriptions.Subscription, reason: str) -> None:
        """Pauses a copy and tells each admin once. The row changes only while it is active, so the notices go out once."""
        if not await self._db.run(lambda c: subscriptions.pause(c, card_id, sub.channel_id)):
            return
        log_event(log, "subscription_paused", level=logging.WARNING, card_id=card_id, place_id=sub.channel_id)
        for admin in self._sorted_admins():
            await self._chat.notify(admin, Notice(reason, card_id=card_id, sub_id=sub.id))

    async def _alert(self, card: cards.Card) -> None:
        for admin in self._sorted_admins():
            await self._chat.notify(admin, Notice("probe_alert", card_id=card.id))

    def _sorted_admins(self) -> list[Any]:
        return sorted(self._admins, key=lambda actor: actor.id)

    async def _manager_state(self, card_id: int, ref: cards.ManagerRef,
                             now_dt: datetime) -> tuple[PowerState, PowerAction | None]:
        manager = self._managers.get(ref.kind)
        if manager is None:
            # A kind that is no longer configured: no request, and no schedule is cached for it.
            return PowerState.UNKNOWN, None
        power = await manager.power_state(ref.ref)
        return power, await self._next_action(card_id, manager, ref, now_dt)

    async def _next_action(self, card_id: int, manager: HostManager, ref: cards.ManagerRef,
                           now_dt: datetime) -> PowerAction | None:
        cached = self._schedules.get(card_id)
        stale = (cached is None or cached.ref != ref
                 or self._clock() - cached.fetched_at >= self._settings.schedule_refresh_seconds)
        if stale:
            try:
                action = await manager.next_power_action(ref.ref, now=now_dt)
            except Exception:  # noqa: BLE001 - the Next line is optional: a failed fetch only hides it
                action = None
            cached = _ScheduleCache(ref, self._clock(), action)
            self._schedules[card_id] = cached
        if cached.action is not None and cached.action.at < now_dt:
            return None  # a cached action that has already passed is hidden until the next refresh
        return cached.action

    async def _probe(self, probe: cards.ProbeRef) -> ProbeResult | ProbeFailed:
        plugin = self._probes.get(probe.kind)
        if plugin is None:
            return ProbeFailed("error")  # a probe kind with no plugin reads as a failed probe
        return await plugin.probe(probe.host, probe.port, self._settings.probe_timeout_seconds)

    def _forget_cards_not_in(self, live_ids: set[int]) -> None:
        """Drops the cached schedule and status of every card not in `live_ids`, the live set of this tick."""
        for entries in (self._schedules, self._statuses):
            for card_id in [card_id for card_id in entries if card_id not in live_ids]:
                del entries[card_id]


def server_surface(card_id: int) -> SurfaceRef:
    return SurfaceRef("server", card_id)


BOARD = SurfaceRef("board", 1)  # the summary board: one per chat
