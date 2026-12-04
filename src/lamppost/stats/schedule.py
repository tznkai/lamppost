# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The weekly report schedule: one local weekday and time, resolved through DST. Pure: callers pass `now`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from lamppost.domain.session_time import local_kind
from lamppost.stats.template import ASCII_WHITESPACE

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_SPEC = re.compile(r"([A-Za-z]{3}) ([0-9]{2}):([0-9]{2})")


@dataclass(frozen=True)
class WeeklyAt:
    weekday: int      # 0 = Monday
    at: time


def parse_weekly_at(text: str) -> WeeklyAt:
    """`MON 09:00`: a three-letter day, any case, then HH:MM. Raises ValueError("malformed") otherwise."""
    match = _SPEC.fullmatch(text.strip(ASCII_WHITESPACE))
    if match is None:
        raise ValueError("malformed")
    day = match[1].lower()
    if day not in _DAYS:
        raise ValueError("malformed")
    hour, minute = int(match[2]), int(match[3])
    if hour > 23 or minute > 59:
        raise ValueError("malformed")
    return WeeklyAt(_DAYS.index(day), time(hour, minute))


def scheduled_instant(week_monday: date, spec: WeeklyAt, tz: ZoneInfo) -> int:
    """The unix time of the spec's wall time on the given week. A wall time in a gap moves forward 15 minutes at a
    time to the first valid one; a repeated wall time takes its first occurrence (fold=0)."""
    wall = datetime.combine(week_monday + timedelta(days=spec.weekday), spec.at)
    while local_kind(wall, tz) == "gap":
        wall += timedelta(minutes=15)
    return int(wall.replace(tzinfo=tz).timestamp())


def current_week(now: int, spec: WeeklyAt, tz: ZoneInfo) -> tuple[str, int]:
    """(week_start ISO date, scheduled unix time) for the local Monday of `now`'s local date."""
    local_day = datetime.fromtimestamp(now, tz).date()
    monday = local_day - timedelta(days=local_day.weekday())
    return monday.isoformat(), scheduled_instant(monday, spec, tz)
