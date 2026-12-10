# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Time-weighted bucket maths: held segments, carry, gaps, off-is-zero, median and capacity. Pure, no I/O."""

import pytest

from lamppost.stats.timeline import BUCKET_SECONDS, FOLD_MIN_OBSERVED, Sample, bucket, segments

S = 900 * 100          # an aligned bucket start (a multiple of 900)
CARRY = 180


def up(ts: int, online: int, max_: int | None = 10) -> Sample:
    return Sample(ts=ts, state="up", online=online, max=max_)


def off(ts: int) -> Sample:
    return Sample(ts=ts, state="off", online=0, max=None)


def failed(ts: int) -> Sample:
    return Sample(ts=ts, state="failed", online=None, max=None)


def every(start: int, stop: int, step: int, make) -> list[Sample]:
    return [make(ts) for ts in range(start, stop, step)]


def test_constants_match_the_design():
    assert BUCKET_SECONDS == 900
    assert FOLD_MIN_OBSERVED == 450


def test_irregular_samples_give_time_weighted_stats_over_the_whole_bucket():
    samples = [up(S + 0, 2), up(S + 100, 4), up(S + 250, 4)] + every(S + 310, S + 900, 60, lambda t: up(t, 4))
    result = bucket(samples, S, CARRY)
    assert result is not None
    assert result.observed_s == 900
    assert result.mean == pytest.approx((2 * 100 + 4 * 800) / 900)
    assert result.min == 2
    assert result.max == 4
    assert result.median == 4


def test_median_takes_the_lower_value_when_the_split_is_even():
    # 2 held for exactly 450 s, then 4 held for exactly 450 s.
    samples = every(S + 0, S + 450, 60, lambda t: up(t, 2)) + every(S + 450, S + 900, 60, lambda t: up(t, 4))
    result = bucket(samples, S, CARRY)
    assert result is not None
    assert result.observed_s == 900
    assert result.median == 2
    assert result.min == 2
    assert result.max == 4


def test_a_lone_sample_holds_for_the_carry_and_no_longer():
    result = bucket([up(S + 0, 3)], S, CARRY)
    assert result is not None
    assert result.observed_s == CARRY
    assert result.mean == 3


def test_failed_samples_do_not_extend_the_previous_hold():
    samples = [up(S + 0, 3), failed(S + 60), failed(S + 120), failed(S + 180), failed(S + 240)]
    result = bucket(samples, S, CARRY)
    assert result is not None
    assert result.observed_s == CARRY


def test_uncovered_time_between_holds_is_a_gap_not_observed():
    samples = [up(S + 0, 3), up(S + 600, 5)]
    result = bucket(samples, S, CARRY)
    assert result is not None
    # [s, s+180) holds 3; [s+600, s+780) holds 5; [s+180, s+600) and [s+780, s+900) are a gap.
    assert result.observed_s == CARRY + CARRY
    assert result.mean == pytest.approx((3 * CARRY + 5 * CARRY) / (2 * CARRY))


def test_a_bucket_with_only_failed_samples_has_no_data():
    assert bucket([failed(S + 0), failed(S + 300)], S, CARRY) is None


def test_a_bucket_with_no_samples_has_no_data():
    assert bucket([], S, CARRY) is None


def test_off_samples_count_as_observed_zero_not_as_a_gap():
    samples = every(S, S + 900, 60, off)
    result = bucket(samples, S, CARRY)
    assert result is not None
    assert result.observed_s == 900
    assert result.mean == 0
    assert result.min == 0
    assert result.max == 0
    assert result.capacity is None


def test_carry_in_from_before_the_bucket_contributes_only_its_remaining_hold():
    result = bucket([up(S - 60, 6)], S, CARRY)
    assert result is not None
    assert result.observed_s == 120
    assert result.mean == 6


def test_a_hold_that_ended_before_the_bucket_contributes_nothing():
    assert bucket([up(S - 200, 6)], S, CARRY) is None


def test_capacity_is_the_largest_max_among_overlapping_up_segments():
    samples = [up(S + 0, 3, 10), up(S + 100, 4, 7)]
    result = bucket(samples, S, CARRY)
    assert result is not None
    assert result.capacity == 10


def test_capacity_skips_a_segment_whose_max_is_none():
    samples = [up(S + 0, 3, 10), up(S + 100, 4, None)]
    result = bucket(samples, S, CARRY)
    assert result is not None
    assert result.capacity == 10


def test_capacity_is_none_when_no_overlapping_segment_has_a_max():
    result = bucket([up(S + 0, 3, None)], S, CARRY)
    assert result is not None
    assert result.capacity is None


def test_segments_are_clipped_to_the_window_and_ignore_samples_after_it():
    samples = [up(S - 60, 6), up(S + 900, 9)]
    assert segments(samples, S, S + 900, CARRY) == [(S, S + 120, 6, 10)]


def test_segments_report_off_as_zero_with_no_capacity():
    assert segments([off(S + 0)], S, S + 900, CARRY) == [(S, S + 180, 0, None)]
