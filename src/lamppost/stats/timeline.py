# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Held segments and 15-minute bucket statistics. Pure: samples in, numbers out."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

BUCKET_SECONDS = 900
FOLD_MIN_OBSERVED = 450
# The default carry: how long a reading holds after its sample. Config (STATS_CARRY_SECONDS) replaces this default.
DEFAULT_CARRY_SECONDS = 180

Segment = tuple[int, int, int, int | None]    # (seg_start, seg_end, value, capacity)


@dataclass(frozen=True)
class Sample:
    ts: int
    state: Literal["up", "off", "failed"]
    online: int | None
    max: int | None


@dataclass(frozen=True)
class BucketStats:
    start_ts: int
    min: int
    max: int
    mean: float
    median: float
    observed_s: int
    capacity: int | None


def segments(samples: Sequence[Sample], start: int, end: int, carry: int) -> list[Segment]:
    """Held segments (seg_start, seg_end, value, capacity) clipped to [start, end).

    Samples are sorted by ts. Each `up` or `off` sample holds its value from its ts until the earlier of the next
    `up`/`off` sample's ts and ts + carry. A `failed` sample holds nothing and does not end the previous hold. Only
    samples with ts < end matter; samples before `start` matter only through their hold.
    """
    holders = [sample for sample in samples if sample.state != "failed"]
    out: list[Segment] = []
    for index, sample in enumerate(holders):
        if sample.ts >= end:
            break
        hold_end = sample.ts + carry
        if index + 1 < len(holders):
            hold_end = min(hold_end, holders[index + 1].ts)
        lo = max(sample.ts, start)
        hi = min(hold_end, end)
        if lo < hi:
            if sample.state == "off":
                out.append((lo, hi, 0, None))
            else:
                out.append((lo, hi, int(sample.online), sample.max))
    return out


def bucket(samples: Sequence[Sample], start: int, carry: int) -> BucketStats | None:
    """Time-weighted stats for [start, start + 900). None when nothing is observed."""
    held = segments(samples, start, start + BUCKET_SECONDS, carry)
    observed = sum(hi - lo for lo, hi, _, _ in held)
    if observed == 0:
        return None
    weighted = sum(value * (hi - lo) for lo, hi, value, _ in held)
    capacities = [cap for _, _, _, cap in held if cap is not None]
    return BucketStats(
        start_ts=start,
        min=min(value for _, _, value, _ in held),
        max=max(value for _, _, value, _ in held),
        mean=weighted / observed,
        median=float(_lower_weighted_median(held, observed)),
        observed_s=observed,
        capacity=max(capacities) if capacities else None,
    )


def _lower_weighted_median(held: Sequence[Segment], observed: int) -> int:
    """The smallest value whose cumulative covered seconds reach at least half of observed."""
    lengths: dict[int, int] = {}
    for lo, hi, value, _ in held:
        lengths[value] = lengths.get(value, 0) + (hi - lo)
    running = 0
    for value in sorted(lengths):
        running += lengths[value]
        if running * 2 >= observed:
            return value
    raise AssertionError("unreachable: lengths sum to observed")
