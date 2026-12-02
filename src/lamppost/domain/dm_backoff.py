# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-user DM-failure backoff, in memory. A failed DM usually means the user has DMs closed, so press replies to that
user are skipped for a while. A restart forgets every block, by design."""

from __future__ import annotations

import time
from collections.abc import Callable

from lamppost.ports import ActorRef

# The notices that bypass the DM backoff: player notices whose DM must reach the player even after a failed DM. The
# adapter's `notify.dm_user` decides the bypass from the notice's reason key against this set, and nothing else.
BYPASS_NOTICES = frozenset({"session_promoted", "session_cancelled", "session_moved", "session_series_stopped",
                            "wake_ready", "wake_expired", "wake_cleared"})


class DmBackoff:
    """Keyed by the actor, so a user is the same key for every caller that reaches the same chat."""

    def __init__(self, seconds: int, *, clock: Callable[[], float] = time.time) -> None:
        self._seconds = seconds
        self._clock = clock
        self._until: dict[ActorRef, float] = {}
        self._last_sweep: float | None = None

    def blocked(self, actor: ActorRef) -> bool:
        until = self._until.get(actor)
        if until is None:
            return False
        if self._clock() >= until:
            del self._until[actor]
            return False
        return True

    def failed(self, actor: ActorRef) -> None:
        now = self._clock()
        self._sweep(now)
        self._until[actor] = now + self._seconds

    def _sweep(self, now: float) -> None:
        """Forgets every block that has run out, at most once per window. A user who is never read again would otherwise
        keep an entry for the life of the process. An expired block and a forgotten one behave the same."""
        if self._last_sweep is not None and now - self._last_sweep < self._seconds:
            return
        self._last_sweep = now
        for actor in [key for key, until in self._until.items() if now >= until]:
            del self._until[actor]

    def succeeded(self, actor: ActorRef) -> None:
        self._until.pop(actor, None)
