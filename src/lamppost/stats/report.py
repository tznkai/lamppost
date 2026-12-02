# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Weekly report data from a server's grid and recent buckets: count-weighted block means and the summary figures.
Pure: the caller decides which buckets are recent."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeAlias

from lamppost.stats.template import Block
from lamppost.stats.timeline import BucketStats
from lamppost.views import WeeklyReport

SUFFICIENT_FOLDS = 7 * 96      # seven days of 96 slots
_SECONDS_PER_HOUR = 3600
_PLAYER_THRESHOLD = 1          # a bucket with at least one player counts toward hours played


@dataclass(frozen=True)
class GridCell:
    sum: float
    n: int


Grid: TypeAlias = tuple[tuple[GridCell | None, ...], ...]   # 7 rows x 96 slots


def cell_values(grid: Grid, blocks: Sequence[Block]) -> tuple[tuple[float | None, ...], ...]:
    """7 x len(blocks): per block, sum(sum) / sum(n) over its slots; None when no slot has data."""
    rows: list[tuple[float | None, ...]] = []
    for row in grid:
        values: list[float | None] = []
        for block in blocks:
            total_sum = 0.0
            total_n = 0
            for cell in row[block.start_slot:block.end_slot]:
                if cell is not None:
                    total_sum += cell.sum
                    total_n += cell.n
            values.append(total_sum / total_n if total_n else None)
        rows.append(tuple(values))
    return tuple(rows)


def _busiest(cells: tuple[tuple[float | None, ...], ...]) -> tuple[int, int] | None:
    """The highest cell; ties go to the earliest weekday, then the earliest block."""
    best: float | None = None
    where: tuple[int, int] | None = None
    for weekday, row in enumerate(cells):
        for index, value in enumerate(row):
            if value is not None and (best is None or value > best):
                best = value
                where = (weekday, index)
    return where


def build_report(*, server_id: int, title: str, week_start: str, grid: Grid, blocks: Sequence[Block],
                 recent: Sequence[BucketStats]) -> WeeklyReport:
    cells = cell_values(grid, blocks)
    folds = sum(cell.n for row in grid for cell in row if cell is not None)
    played_s = sum(bucket.observed_s for bucket in recent if bucket.max >= _PLAYER_THRESHOLD)
    return WeeklyReport(
        server_id=server_id,
        title=title,
        week_start=week_start,
        blocks=tuple(blocks),
        cells=cells,
        busiest=_busiest(cells),
        peak=max((bucket.max for bucket in recent), default=None),
        hours_played=round(played_s / _SECONDS_PER_HOUR, 1),
        insufficient_data=folds < SUFFICIENT_FOLDS,
    )
