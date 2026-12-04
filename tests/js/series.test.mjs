// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for series.mjs: the metric lines with a null at every missing 900 s step, and the min-max band.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { band, toSeries } from '../../src/lamppost_web/static/series.mjs';

const bucket = (start, min, max, mean, median = mean) => ({
  start, min, max, mean, median, observed_s: 900, capacity: 20,
});

test('toSeries gives the metric per bucket start', () => {
  const buckets = [bucket(0, 1, 3, 2), bucket(900, 2, 4, 3)];
  assert.deepEqual(toSeries(buckets, 'mean'), [[0, 2], [900, 3]]);
  assert.deepEqual(toSeries(buckets, 'max'), [[0, 3], [900, 4]]);
  assert.deepEqual(toSeries(buckets, 'min'), [[0, 1], [900, 2]]);
});

test('toSeries puts a null at a missing 900 s step, so the line breaks there', () => {
  const buckets = [bucket(0, 1, 1, 1), bucket(900, 2, 2, 2), bucket(2700, 3, 3, 3)];
  assert.deepEqual(toSeries(buckets, 'mean'), [[0, 1], [900, 2], [1800, null], [2700, 3]]);
});

test('toSeries adds no null where the steps are consecutive', () => {
  const buckets = [bucket(0, 1, 1, 1), bucket(900, 2, 2, 2), bucket(1800, 3, 3, 3)];
  assert.deepEqual(toSeries(buckets, 'mean'), [[0, 1], [900, 2], [1800, 3]]);
});

test('toSeries clips to the given range', () => {
  const buckets = [bucket(0, 1, 1, 1), bucket(900, 2, 2, 2), bucket(1800, 3, 3, 3)];
  assert.deepEqual(toSeries(buckets, 'mean', { from: 900, to: 1800 }), [[900, 2]]);
});

test('band gives the min as the base and max minus min as the spread', () => {
  const buckets = [bucket(0, 2, 5, 3), bucket(900, 4, 4, 4)];
  const { base, spread } = band(buckets);
  assert.deepEqual(base, [[0, 2], [900, 4]]);
  assert.deepEqual(spread, [[0, 3], [900, 0]]);
});

test('band puts a null in both the base and the spread at a gap', () => {
  const buckets = [bucket(0, 2, 5, 3), bucket(1800, 4, 6, 5)];
  const { base, spread } = band(buckets);
  assert.deepEqual(base, [[0, 2], [900, null], [1800, 4]]);
  assert.deepEqual(spread, [[0, 3], [900, null], [1800, 2]]);
});
