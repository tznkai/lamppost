// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for heatmap_data.mjs: the two-week fold into the weekday and quarter-hour grid, which must match the
// core's sweep fold (lamppost.stats.sweep._fold, with its FOLD_MIN_OBSERVED rule), and the custom-series rectangles.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { cellsToRects, gridFromBuckets, slotOf } from '../../src/lamppost_web/static/heatmap_data.mjs';

const utc = (year, month, day, hour, minute) => Date.UTC(year, month - 1, day, hour, minute) / 1000;

const bucket = (start, mean, observed = 900) => ({
  start, min: mean, max: mean, mean, median: mean, observed_s: observed, capacity: 20,
});

test('a 13:15 UTC Monday bucket in Europe/Berlin folds into weekday 0, slot 57, as the core test does', () => {
  const grid = gridFromBuckets([bucket(utc(2026, 12, 7, 13, 15), 5)], 'Europe/Berlin');
  assert.equal(grid.length, 7);
  assert.equal(grid[0].length, 96);
  assert.deepEqual(grid[0][57], { sum: 5, n: 1 });
  assert.equal(grid[0][56].n, 0);
});

test('the grid holds {sum: 0, n: 0} wherever no bucket folds', () => {
  const grid = gridFromBuckets([], 'UTC');
  assert.deepEqual(grid[3][40], { sum: 0, n: 0 });
});

test('a bucket observed for less than 450 s does not fold, and one at 450 s does', () => {
  const grid = gridFromBuckets(
    [bucket(utc(2026, 12, 7, 13, 15), 5, 449), bucket(utc(2026, 12, 7, 13, 30), 7, 450)],
    'Europe/Berlin',
  );
  assert.deepEqual(grid[0][57], { sum: 0, n: 0 });
  assert.deepEqual(grid[0][58], { sum: 7, n: 1 });
});

test('a repeated local hour counts both of its occurrences in the same slot', () => {
  // Europe/Berlin falls back on Sunday 2026-10-25 at 01:00 UTC: 02:00 CEST at 00:00 UTC and 02:00 CET at 01:00 UTC.
  const grid = gridFromBuckets(
    [bucket(utc(2026, 10, 25, 0, 0), 4), bucket(utc(2026, 10, 25, 1, 0), 6)],
    'Europe/Berlin',
  );
  assert.deepEqual(grid[6][8], { sum: 10, n: 2 });
});

test('a skipped local hour has no bucket to fold, so its slots stay empty', () => {
  // Europe/Berlin springs forward on 2026-03-29 at 01:00 UTC: 02:00 CET jumps to 03:00 CEST.
  const grid = gridFromBuckets([bucket(utc(2026, 3, 29, 1, 0), 9)], 'Europe/Berlin');
  assert.deepEqual(grid[6][12], { sum: 9, n: 1 });
  assert.deepEqual(grid[6][8], { sum: 0, n: 0 });
});

test('cellsToRects gives one [x0, x1, weekday, value] row per non-null cell', () => {
  const blocks = [{ startSlot: 0, endSlot: 8 }, { startSlot: 8, endSlot: 96 }];
  const cells = [[2.5, null], ...Array.from({ length: 6 }, () => [null, null])];
  assert.deepEqual(cellsToRects(cells, blocks), [[0, 8, 0, 2.5]]);
});

test('slotOf gives the local weekday and quarter-hour slot of a bucket start', () => {
  assert.deepEqual(slotOf(utc(2026, 12, 7, 13, 15), 'Europe/Berlin'), { weekday: 0, slot: 57 });
  assert.deepEqual(slotOf(utc(2026, 12, 6, 23, 45), 'UTC'), { weekday: 6, slot: 95 });
});

test('slotOf builds at most one Intl formatter for a zone, however many buckets it reads', () => {
  const RealFormat = Intl.DateTimeFormat;
  let built = 0;
  Intl.DateTimeFormat = function CountingFormat(...args) {
    built += 1;
    return new RealFormat(...args);
  };
  try {
    for (let index = 0; index < 5000; index += 1) slotOf(utc(2026, 12, 7, 13, 15) + index * 900, 'Pacific/Kiritimati');
  } finally {
    Intl.DateTimeFormat = RealFormat;
  }
  assert.ok(built <= 1, `built ${built} formatters`);
});
