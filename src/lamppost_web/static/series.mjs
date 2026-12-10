// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Time-series points for the chart: [timestamp, value] pairs, where a missing 900 s step gets one null point. With
// connectNulls off, ECharts breaks the line at a null, so a gap stays a gap.

export const STEP_S = 900;

// One series from the buckets, value(bucket) per bucket. Buckets outside [from, to) are left out when given.
function series(buckets, value, { from = -Infinity, to = Infinity } = {}) {
  const kept = buckets
    .filter((bucket) => bucket.start >= from && bucket.start < to)
    .sort((a, b) => a.start - b.start);
  const points = [];
  kept.forEach((bucket, index) => {
    points.push([bucket.start, value(bucket)]);
    const next = kept[index + 1];
    if (next !== undefined && next.start - bucket.start > STEP_S) {
      points.push([bucket.start + STEP_S, null]);
    }
  });
  return points;
}

export function toSeries(buckets, metric, opts = {}) {
  return series(buckets, (bucket) => bucket[metric], opts);
}

// The min-max band, for a stacked pair: a transparent base at the min, then the spread up to the max.
export function band(buckets, opts = {}) {
  return {
    base: series(buckets, (bucket) => bucket.min, opts),
    spread: series(buckets, (bucket) => bucket.max - bucket.min, opts),
  };
}
