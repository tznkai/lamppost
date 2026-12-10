# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Turns source results into one card status.

Pure functions only. The state tables live here and nowhere else.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from lamppost.ports import (
    PlayerCounts,
    PowerState,
    ProbeDetails,
    ProbeFailed,
    ProbeResult,
)


class StatusKind(enum.Enum):
    UNAVAILABLE = "unavailable"
    ASLEEP = "asleep"
    WAKING = "waking"
    GOING_TO_SLEEP = "going_to_sleep"
    UNKNOWN = "unknown"
    READY = "ready"
    NOT_RESPONDING = "not_responding"


@dataclass(frozen=True)
class CardStatus:
    kind: StatusKind
    counts: PlayerCounts | None = None
    details: ProbeDetails | None = None


@dataclass(frozen=True)
class Resolution:
    status: CardStatus | None  # None means no status line
    failing_since: int | None
    alert_sent: bool  # persisted flag
    alert_now: bool  # send the DM now


_MANAGER_ONLY = {
    PowerState.SUSPENDED: StatusKind.UNAVAILABLE,
    PowerState.OFFLINE: StatusKind.ASLEEP,
    PowerState.STARTING: StatusKind.WAKING,
    PowerState.STOPPING: StatusKind.GOING_TO_SLEEP,
    PowerState.UNKNOWN: StatusKind.UNKNOWN,
}


def resolve(
    *,
    has_manager: bool,
    power: PowerState | None,
    has_probe: bool,
    probe: ProbeResult | ProbeFailed | None,
    failing_since: int | None,
    alert_sent: bool,
    now: int,
    grace: int,
) -> Resolution:
    """Resolve one card's status. A probe slot with no result (`probe is None`) counts as a failed probe."""
    if not has_manager and not has_probe:
        return Resolution(None, None, False, False)

    if not has_manager:
        if isinstance(probe, ProbeResult):
            return Resolution(_ready_with(probe), None, False, False)
        return Resolution(CardStatus(StatusKind.NOT_RESPONDING), None, alert_sent, False)

    if power is not PowerState.RUNNING:
        return Resolution(CardStatus(_MANAGER_ONLY[power]), None, alert_sent, False)

    if not has_probe:
        return Resolution(CardStatus(StatusKind.READY), None, False, False)

    if isinstance(probe, ProbeResult):
        return Resolution(_ready_with(probe), None, False, False)

    since = failing_since if failing_since is not None else now
    if now - since < grace:
        return Resolution(CardStatus(StatusKind.WAKING), since, alert_sent, False)
    return Resolution(CardStatus(StatusKind.READY), since, True, not alert_sent)


def _ready_with(probe: ProbeResult) -> CardStatus:
    return CardStatus(StatusKind.READY, counts=probe.counts, details=probe.details)
