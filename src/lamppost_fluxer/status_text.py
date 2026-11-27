# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The wording for a card's status line and for the next scheduled power action.

The core decides the status kind and the action; this module turns them into Fluxer text.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.ports import PowerAction
from lamppost_fluxer import text

# Confirmed live (docs/fluxer-notes.md, "Timestamp markup"): <t:...:R> and <t:...:f> render as local times on
# web and mobile. False selects the plain-text forms.
USE_TIMESTAMP_MARKUP = True

_LABELS = {
    StatusKind.UNAVAILABLE: text.STATUS_UNAVAILABLE,
    StatusKind.ASLEEP: text.STATUS_ASLEEP,
    StatusKind.WAKING: text.STATUS_WAKING,
    StatusKind.GOING_TO_SLEEP: text.STATUS_GOING_TO_SLEEP,
    StatusKind.UNKNOWN: text.STATUS_UNKNOWN,
    StatusKind.READY: text.STATUS_READY,
    StatusKind.NOT_RESPONDING: text.STATUS_NOT_RESPONDING,
}

_NEXT_LABELS = {
    "restart": text.NEXT_RESTART,
    "stop": text.NEXT_SLEEP,
    "kill": text.NEXT_SLEEP,
    "start": text.NEXT_WAKE,
}


def status_label(status: CardStatus) -> str:
    if status.kind is StatusKind.READY and status.counts is not None:
        return text.READY_COUNTS.format(online=status.counts.online, max=status.counts.max)
    return _LABELS[status.kind]


def next_action_text(action: PowerAction, now: datetime) -> str:
    label = _NEXT_LABELS[action.kind]
    delta = action.at - now
    if USE_TIMESTAMP_MARKUP:
        ts = int(action.at.timestamp())
        when = f"<t:{ts}:R>" if delta < timedelta(days=1) else f"<t:{ts}:f>"
    elif delta < timedelta(hours=2):
        when = text.IN_MINUTES.format(n=max(1, int(delta.total_seconds() // 60)))
    elif delta < timedelta(days=1):
        when = text.IN_HOURS.format(n=int(delta.total_seconds() // 3600))
    else:
        when = action.at.strftime("%a %H:%M")  # in next_run_at's own offset
    return f"{label} {when}"
