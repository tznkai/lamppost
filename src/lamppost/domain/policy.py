# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may act as an admin, and how often a non-admin or a press may act. The composition root builds `Admins` from
configuration; the core only asks it. The limiters are in memory, keyed by `ActorRef`, and read a clock or a `now` the
caller passes, so a test can stub time."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable, Hashable, Iterator
from dataclasses import dataclass

from lamppost.logs import log_event
from lamppost.ports import ActorRef

log = logging.getLogger(__name__)

NON_ADMIN_LIMIT = 5      # DM commands, replies and DM reactions per window, per non-admin user
NON_ADMIN_WINDOW = 60.0  # seconds


@dataclass(frozen=True)
class Admins:
    actors: frozenset[ActorRef]

    def is_admin(self, actor: ActorRef) -> bool:
        return actor in self.actors

    def __iter__(self) -> Iterator[ActorRef]:
        return iter(self.actors)


class NonAdminLimiter:
    """5 DM commands, replies or DM reactions per 60 s per non-admin actor. Admins are exempt. A refusal is logged with no
    actor id, and the caller drops the event silently."""

    def __init__(self, admins: Admins, *, clock: Callable[[], float] = time.time) -> None:
        self._admins = admins
        self._clock = clock
        self._hits: dict[ActorRef, deque[float]] = {}
        self._last_sweep: float | None = None

    def admit(self, actor: ActorRef) -> bool:
        if self._admins.is_admin(actor):
            return True
        now = self._clock()
        self._sweep(now)
        hits = self._hits.get(actor)
        if hits is None:
            hits = self._hits[actor] = deque()
        cutoff = now - NON_ADMIN_WINDOW
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= NON_ADMIN_LIMIT:
            log_event(log, "dm_rate_limited")
            return False
        hits.append(now)
        return True

    def _sweep(self, now: float) -> None:
        """Forgets every actor whose newest hit is outside the window, at most once per window. Without it each actor who
        ever sent a command would keep an entry for the life of the process. A forgotten actor has no hits left in the
        window, so the next admit behaves exactly as it would have."""
        if self._last_sweep is not None and now - self._last_sweep < NON_ADMIN_WINDOW:
            return
        self._last_sweep = now
        cutoff = now - NON_ADMIN_WINDOW
        for actor in [a for a, hits in self._hits.items() if not hits or hits[-1] <= cutoff]:
            del self._hits[actor]


class PressLimiter:
    """A user's press on a card and action is absorbed inside `user_window` seconds of the last one handled. A card takes
    at most `card_burst` handled presses inside `card_window` seconds. Only a handled press moves the windows."""

    def __init__(self, *, user_window: float, card_window: float, card_burst: int) -> None:
        self._user_window = user_window
        self._card_window = card_window
        self._card_burst = card_burst
        self._user_last: dict[tuple[ActorRef, int, Hashable], float] = {}   # when an actor's press was last handled
        self._card_times: dict[int, deque[float]] = {}                      # when each card's presses were last handled
        self._last_prune = float("-inf")                                    # when the two maps above were last pruned

    def refusal(self, actor: ActorRef, card_id: int, now: float, action: Hashable = None) -> str | None:
        """None when the press is handled, else the reason key it is absorbed for. Only a handled press moves the windows."""
        if now - self._last_prune >= self._user_window:
            self._prune(now)
        key = (actor, card_id, action)
        last = self._user_last.get(key)
        if last is not None and now - last < self._user_window:
            return "user_window"
        times = self._card_times.get(card_id, deque())
        cutoff = now - self._card_window
        while times and times[0] <= cutoff:
            times.popleft()
        if not times:
            self._card_times.pop(card_id, None)
        if len(times) >= self._card_burst:
            return "card_burst"
        times.append(now)
        self._card_times[card_id] = times
        self._user_last[key] = now
        return None

    def admit(self, actor: ActorRef, card_id: int, now: float, action: Hashable = None) -> bool:
        return self.refusal(actor, card_id, now, action) is None

    def _prune(self, now: float) -> None:
        """Drops every entry that can no longer change a decision: an actor's last press outside the user window, and a
        card's presses outside the card window. A card left with none is dropped. Runs at most once per user window, so
        the cost is spread out and the maps hold only what the windows still need."""
        self._last_prune = now
        user_cutoff = now - self._user_window
        for key in [key for key, last in self._user_last.items() if last <= user_cutoff]:
            del self._user_last[key]
        card_cutoff = now - self._card_window
        for card_id in list(self._card_times):
            times = self._card_times[card_id]
            while times and times[0] <= card_cutoff:
                times.popleft()
            if not times:
                del self._card_times[card_id]
