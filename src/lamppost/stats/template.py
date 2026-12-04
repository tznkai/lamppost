# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Heatmap block template: a comma-separated list of quarter-hour boundaries and ranges, parsed into day blocks. Pure."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

SLOTS = 96
DEFAULT_HEATMAP_BLOCKS = "02:00,08:00,15:00-24:00/15m"   # the STATS_HEATMAP_BLOCKS default, shared by the adapter and the web applet
_DAY_MINUTES = 1440

# [0-9], not \d: the core's \d also matches other decimal digits, and the browser parser accepts only 0-9.
_BOUNDARY = re.compile(r"([0-9]{2}):([0-9]{2})")
_RANGE = re.compile(r"([0-9]{2}:[0-9]{2})-([0-9]{2}:[0-9]{2})/([0-9]+)m")
# Whitespace is ASCII only, the same as the browser parser: str.strip() also removes \x1c-\x1f and \x85.
ASCII_WHITESPACE = " \t\n\r\f\v"


class TemplateError(ValueError):
    def __init__(self, rule: str) -> None:      # rule: "malformed" | "off_quarter_hour" | "not_increasing" | "bad_step"
        super().__init__(rule)
        self.rule = rule


@dataclass(frozen=True)
class Block:
    start_slot: int     # inclusive, 0..95
    end_slot: int       # exclusive, 1..96


def _minutes(text: str, *, allow_end: bool = False) -> int:
    match = _BOUNDARY.fullmatch(text)
    if match is None:
        raise TemplateError("malformed")
    hour, minute = int(match[1]), int(match[2])
    is_day_end = allow_end and hour == 24 and minute == 0
    if minute > 59 or (hour > 23 and not is_day_end):
        raise TemplateError("malformed")
    return hour * 60 + minute


def _quarter(minutes: int) -> None:
    if minutes % 15:
        raise TemplateError("off_quarter_hour")


def _entry_minutes(entry: str) -> list[int]:
    """The boundaries one entry adds, in minutes after midnight."""
    ranged = _RANGE.fullmatch(entry)
    if ranged is not None:
        start = _minutes(ranged[1])
        end = _minutes(ranged[2], allow_end=True)
        _quarter(start)
        _quarter(end)
        step = int(ranged[3])
        if step <= 0 or step % 15:
            raise TemplateError("bad_step")
        if end <= start:
            raise TemplateError("not_increasing")
        if (end - start) % step:
            raise TemplateError("bad_step")
        # Midnight is implicit: a range may start at 00:00, and that instant adds no boundary.
        return [minute for minute in range(start, end + 1, step) if 0 < minute < _DAY_MINUTES]
    if _BOUNDARY.fullmatch(entry) is None:
        raise TemplateError("malformed")
    single = _minutes(entry)
    _quarter(single)
    return [single]


def parse_template(text: str) -> tuple[Block, ...]:
    if not text.strip(ASCII_WHITESPACE):
        return (Block(0, SLOTS),)
    minutes: list[int] = []
    for raw in text.split(","):
        entry = raw.strip(ASCII_WHITESPACE)
        if not entry:
            raise TemplateError("malformed")
        minutes.extend(_entry_minutes(entry))
    previous = 0
    for minute in minutes:
        if minute <= previous:
            raise TemplateError("not_increasing")
        previous = minute
    cuts = [minute // 15 for minute in minutes]
    starts = [0, *cuts]
    ends = [*cuts, SLOTS]
    return tuple(Block(start, end) for start, end in zip(starts, ends, strict=True))


def _hhmm(slot: int) -> str:
    minutes = slot * 15
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def format_template(blocks: Sequence[Block]) -> str:
    """The canonical form. A run of three or more equal-width blocks becomes one range, so the result parses back to
    the same blocks. A run that reaches the end of the day is written up to 24:00. A range may start at 00:00, so a run
    from midnight is written from 00:00; a plain midnight boundary is never written, since midnight is implicit."""
    entries: list[str] = []
    index = 0
    while index < len(blocks):
        block = blocks[index]
        width = block.end_slot - block.start_slot
        run = 1
        while index + run < len(blocks) and blocks[index + run].end_slot - blocks[index + run].start_slot == width:
            run += 1
        if run >= 3:
            last = block.start_slot + (run - 1) * width
            if blocks[index + run - 1].end_slot == SLOTS:
                last = SLOTS   # a run that reaches the end of the day is written up to 24:00
            entries.append(f"{_hhmm(block.start_slot)}-{_hhmm(last)}/{width * 15}m")
        else:
            entries.extend(_hhmm(block.start_slot + k * width) for k in range(run) if block.start_slot + k * width > 0)
        index += run
    return ",".join(entries)
