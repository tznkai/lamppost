# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Weekly report maths: count-weighted cell means, busiest block, peak, hours played and the no-data flag. Pure."""

import pytest

from lamppost.stats.report import GridCell, build_report, cell_values
from lamppost.stats.template import Block
from lamppost.stats.timeline import BucketStats
from lamppost.views import WeeklyReport


def empty_grid():
    return tuple(tuple(None for _ in range(96)) for _ in range(7))


def with_cells(grid, cells):
    rows = [list(row) for row in grid]
    for (weekday, slot), cell in cells.items():
        rows[weekday][slot] = cell
    return tuple(tuple(row) for row in rows)


def bucket(max_: int, observed_s: int = 900, start_ts: int = 0) -> BucketStats:
    return BucketStats(start_ts=start_ts, min=0, max=max_, mean=float(max_), median=float(max_),
                       observed_s=observed_s, capacity=None)


ALL_DAY = (Block(0, 96),)


def test_cell_values_are_count_weighted_across_a_block():
    # Slots 0 and 1 are one block: sum 10 over 2 folds, and sum 3 over 1 fold. (10 + 3) / 3, not (5 + 3) / 2.
    grid = with_cells(empty_grid(), {(0, 0): GridCell(10.0, 2), (0, 1): GridCell(3.0, 1)})
    values = cell_values(grid, (Block(0, 2), Block(2, 96)))
    assert values[0][0] == pytest.approx(13 / 3)


def test_a_block_with_no_data_is_none():
    grid = with_cells(empty_grid(), {(0, 0): GridCell(4.0, 2)})
    values = cell_values(grid, (Block(0, 2), Block(2, 96)))
    assert values[0][1] is None
    assert values[1][0] is None


def test_cell_values_has_seven_rows_of_one_entry_per_block():
    values = cell_values(empty_grid(), (Block(0, 8), Block(8, 32), Block(32, 96)))
    assert len(values) == 7
    assert all(len(row) == 3 for row in values)


def test_a_grid_with_671_folds_is_insufficient_data():
    grid = with_cells(empty_grid(), {(0, 0): GridCell(1.0, 671)})
    assert build_report(server_id=1, title="t", week_start="2026-11-30", grid=grid, blocks=ALL_DAY,
                        recent=[]).insufficient_data is True


def test_a_grid_with_672_folds_is_sufficient():
    grid = with_cells(empty_grid(), {(0, 0): GridCell(1.0, 672)})
    assert build_report(server_id=1, title="t", week_start="2026-11-30", grid=grid, blocks=ALL_DAY,
                        recent=[]).insufficient_data is False


def test_busiest_is_the_highest_cell():
    grid = with_cells(empty_grid(), {(2, 5): GridCell(9.0, 1), (4, 0): GridCell(3.0, 1)})
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=grid,
                          blocks=(Block(0, 4), Block(4, 96)), recent=[])
    assert report.busiest == (2, 1)


def test_busiest_ties_break_by_earliest_weekday_then_earliest_block():
    # Blocks are slots 0-3 and 4-95. Both tied cells hold 5: weekday 3 block 0, and weekday 1 block 1.
    grid = with_cells(empty_grid(), {
        (3, 0): GridCell(5.0, 1),
        (1, 9): GridCell(5.0, 1),
    })
    blocks = (Block(0, 4), Block(4, 96))
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=grid, blocks=blocks, recent=[])
    assert report.busiest == (1, 1)


def test_busiest_tie_within_one_weekday_takes_the_earliest_block():
    grid = with_cells(empty_grid(), {(2, 0): GridCell(5.0, 1), (2, 9): GridCell(5.0, 1)})
    blocks = (Block(0, 4), Block(4, 96))
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=grid, blocks=blocks, recent=[])
    assert report.busiest == (2, 0)


def test_busiest_is_none_when_every_cell_is_none():
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=empty_grid(), blocks=ALL_DAY,
                          recent=[])
    assert report.busiest is None


def test_peak_is_the_largest_bucket_max_over_the_recent_buckets():
    recent = [bucket(4), bucket(9, start_ts=900), bucket(2, start_ts=1800)]
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=empty_grid(), blocks=ALL_DAY,
                          recent=recent)
    assert report.peak == 9


def test_peak_is_none_with_no_recent_buckets():
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=empty_grid(), blocks=ALL_DAY,
                          recent=[])
    assert report.peak is None


def test_hours_played_counts_observed_time_of_buckets_with_a_player():
    recent = [bucket(2, observed_s=900), bucket(0, observed_s=900), bucket(1, observed_s=1800, start_ts=900)]
    report = build_report(server_id=1, title="t", week_start="2026-11-30", grid=empty_grid(), blocks=ALL_DAY,
                          recent=recent)
    # (900 + 1800) / 3600 = 0.75, rounded to one decimal.
    assert report.hours_played == 0.8


def test_the_report_carries_its_inputs_and_cells():
    grid = with_cells(empty_grid(), {(0, 0): GridCell(6.0, 2)})
    report = build_report(server_id=7, title="Valley", week_start="2026-11-30", grid=grid,
                          blocks=(Block(0, 96),), recent=[])
    assert isinstance(report, WeeklyReport)
    assert report.server_id == 7
    assert report.title == "Valley"
    assert report.week_start == "2026-11-30"
    assert report.blocks == (Block(0, 96),)
    assert report.cells[0][0] == 3.0
