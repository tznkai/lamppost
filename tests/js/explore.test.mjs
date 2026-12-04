// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for explore.mjs: the pure pieces the page's controls drive. Boundaries and blocks, the server combination,
// the weekday and hour mask, the brushed range, and the bucket starts that a heatmap cell selects.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  activeCell, blocksFromCuts, bucketsInRange, clampCut, combineGrids, cutBounds, cutsOf, filterBuckets, keyCut,
  matchingStarts, maskGrid,
} from '../../src/lamppost_web/static/explore.mjs';
import { emptyGrid } from '../../src/lamppost_web/static/heatmap_data.mjs';
import { parseTemplate } from '../../src/lamppost_web/static/template.mjs';

const utc = (year, month, day, hour, minute) => Date.UTC(year, month - 1, day, hour, minute) / 1000;

test('blocksFromCuts builds the blocks that the cut slots start', () => {
  assert.deepEqual(blocksFromCuts([8, 32]), [
    { startSlot: 0, endSlot: 8 }, { startSlot: 8, endSlot: 32 }, { startSlot: 32, endSlot: 96 },
  ]);
  assert.deepEqual(blocksFromCuts([]), [{ startSlot: 0, endSlot: 96 }]);
});

test('cutsOf lists the block starts after midnight, which round-trips through blocksFromCuts', () => {
  const blocks = parseTemplate('02:00,08:00,15:00-24:00/15m');
  assert.deepEqual(cutsOf(blocks).slice(0, 3), [8, 32, 60]);
  assert.deepEqual(blocksFromCuts(cutsOf(blocks)), blocks);
});

test('combineGrids adds the sums and counts of each slot', () => {
  const left = emptyGrid();
  const right = emptyGrid();
  left[1][4] = { sum: 2, n: 1 };
  right[1][4] = { sum: 3, n: 2 };
  right[2][0] = { sum: 1, n: 1 };
  const combined = combineGrids([left, right]);
  assert.deepEqual(combined[1][4], { sum: 5, n: 3 });
  assert.deepEqual(combined[2][0], { sum: 1, n: 1 });
  assert.deepEqual(combined[0][0], { sum: 0, n: 0 });
});

test('maskGrid empties the weekdays and hours that are not selected', () => {
  const grid = emptyGrid();
  for (const row of grid) row.forEach((cell) => Object.assign(cell, { sum: 4, n: 2 }));
  // Hours 8 to 10 are slots 32 to 39.
  const masked = maskGrid(grid, [0, 6], 8, 10);
  assert.deepEqual(masked[0][32], { sum: 4, n: 2 });
  assert.deepEqual(masked[0][39], { sum: 4, n: 2 });
  assert.deepEqual(masked[0][40], { sum: 0, n: 0 });
  assert.deepEqual(masked[0][31], { sum: 0, n: 0 });
  assert.deepEqual(masked[3][35], { sum: 0, n: 0 });
  assert.deepEqual(masked[6][35], { sum: 4, n: 2 });
});

test('bucketsInRange keeps buckets starting inside the range, and every bucket when there is none', () => {
  const buckets = [{ start: 100 }, { start: 200 }, { start: 300 }];
  assert.deepEqual(bucketsInRange(buckets, [150, 300]), [{ start: 200 }]);
  assert.deepEqual(bucketsInRange(buckets, null), buckets);
});

test('matchingStarts picks the bucket starts that fall in a heatmap cell', () => {
  const blocks = parseTemplate('02:00,08:00,15:00-24:00/15m');
  const inside = utc(2026, 12, 7, 13, 15);       // Monday 14:15 in Berlin, slot 57
  const outside = utc(2026, 12, 7, 15, 0);       // Monday 16:00 in Berlin, slot 64, a later block
  const buckets = [{ start: inside }, { start: outside }];
  const blockIndex = blocks.findIndex((block) => block.startSlot <= 57 && 57 < block.endSlot);
  const starts = matchingStarts(buckets, { weekday: 0, block: blockIndex }, blocks, 'Europe/Berlin');
  assert.deepEqual([...starts], [inside]);
});

test('matchingStarts is empty for a cell with no bucket', () => {
  const blocks = parseTemplate('');
  const starts = matchingStarts([{ start: utc(2026, 12, 7, 13, 15) }], { weekday: 3, block: 0 }, blocks, 'UTC');
  assert.equal(starts.size, 0);
});

test('filterBuckets keeps the buckets on the chosen weekdays and within the hour range, in the zone', () => {
  const mondayAfternoon = utc(2026, 12, 7, 13, 15);   // Berlin: Monday 14:15
  const tuesdayAfternoon = utc(2026, 12, 8, 13, 15);  // Berlin: Tuesday 14:15
  const buckets = [{ start: mondayAfternoon }, { start: tuesdayAfternoon }];
  assert.deepEqual(filterBuckets(buckets, 'Europe/Berlin', [0], 14, 15), [{ start: mondayAfternoon }]);
  assert.deepEqual(filterBuckets(buckets, 'Europe/Berlin', [0, 1], 15, 24), []);
  assert.deepEqual(filterBuckets(buckets, 'Europe/Berlin', [0, 1], 0, 24), buckets);
});

test('activeCell keeps a cell whose block exists in the template, and drops one that does not', () => {
  const blocks = parseTemplate('02:00,08:00,15:00-24:00/15m');
  assert.deepEqual(activeCell({ weekday: 2, block: 1 }, blocks), { weekday: 2, block: 1 });
  assert.equal(activeCell({ weekday: 0, block: blocks.length }, blocks), null);
  assert.equal(activeCell({ weekday: 0, block: 999999 }, parseTemplate('')), null);
  assert.equal(activeCell(null, blocks), null);
});

test('cutBounds keeps each boundary between its neighbours, from 00:15 (slot 1) to 23:45 (slot 95)', () => {
  assert.deepEqual(cutBounds([8, 32], 0), { low: 1, high: 31 });
  assert.deepEqual(cutBounds([8, 32], 1), { low: 9, high: 95 });
  assert.deepEqual(cutBounds([8], 0), { low: 1, high: 95 });
  assert.deepEqual(cutBounds([95], 0), { low: 1, high: 95 });
});

test('clampCut moves a boundary towards a slot but never past its neighbour or the day ends', () => {
  assert.equal(clampCut([8, 32], 0, 40), 31);
  assert.equal(clampCut([8, 32], 0, -5), 1);
  assert.equal(clampCut([8, 32], 0, 20), 20);
  assert.equal(clampCut([8, 32], 1, 2), 9);
  assert.equal(clampCut([8, 32], 1, 96), 95);
});

test('keyCut moves a boundary one quarter-hour with the arrow keys, and to its limits with Home and End', () => {
  assert.equal(keyCut([8, 32], 0, 'ArrowRight'), 9);
  assert.equal(keyCut([8, 32], 0, 'ArrowLeft'), 7);
  assert.equal(keyCut([8, 32], 0, 'Home'), 1);
  assert.equal(keyCut([8, 32], 0, 'End'), 31);
  assert.equal(keyCut([8, 32], 1, 'Home'), 9);
  assert.equal(keyCut([8, 32], 1, 'End'), 95);
});

test('keyCut keeps a boundary at its limit and ignores keys it does not use', () => {
  assert.equal(keyCut([1], 0, 'ArrowLeft'), 1);
  assert.equal(keyCut([95], 0, 'ArrowRight'), 95);
  assert.equal(keyCut([8], 0, 'a'), null);
  assert.equal(keyCut([8], 0, 'Enter'), null);
});
