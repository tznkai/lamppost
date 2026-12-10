// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Pure helpers for the explorer page: the template's blocks from its cut slots, the server combination, the weekday
// and hour mask, the brushed range, and the bucket starts a heatmap cell selects. No DOM, no network.

import { emptyGrid, slotOf } from './heatmap_data.mjs';
import { SLOTS } from './template.mjs';

// The blocks that cut slots start (cuts are the slots after midnight where a block begins, ascending).
export function blocksFromCuts(cuts) {
  const starts = [0, ...cuts];
  const ends = [...cuts, SLOTS];
  return starts.map((startSlot, index) => ({ startSlot, endSlot: ends[index] }));
}

// The cut slots of a template: its block starts after midnight.
export function cutsOf(blocks) {
  return blocks.map((block) => block.startSlot).filter((slot) => slot > 0);
}

// Sums the sums and counts of each slot over several grids (one per server).
export function combineGrids(grids) {
  if (grids.length === 0) return emptyGrid();
  const combined = emptyGrid();
  for (const grid of grids) {
    grid.forEach((row, weekday) => row.forEach((cell, slot) => {
      combined[weekday][slot].sum += cell.sum;
      combined[weekday][slot].n += cell.n;
    }));
  }
  return combined;
}

// Empties every cell outside the chosen weekdays and the hour range [hourFrom, hourTo) (whole hours, 0 to 24).
export function maskGrid(grid, weekdays, hourFrom, hourTo) {
  return grid.map((row, weekday) => row.map((cell, slot) => {
    const inHours = slot >= hourFrom * 4 && slot < hourTo * 4;
    return weekdays.includes(weekday) && inHours ? cell : { sum: 0, n: 0 };
  }));
}

// The buckets that start inside a range of epoch seconds [from, to). A null range keeps every bucket.
export function bucketsInRange(buckets, range) {
  if (range === null) return buckets;
  const [from, to] = range;
  return buckets.filter((bucket) => bucket.start >= from && bucket.start < to);
}

// The buckets whose local weekday is chosen and whose local hour is in [hourFrom, hourTo), in the zone.
export function filterBuckets(buckets, zone, weekdays, hourFrom, hourTo) {
  return buckets.filter((bucket) => {
    const { weekday, slot } = slotOf(bucket.start, zone);
    const hour = Math.floor(slot / 4);
    return weekdays.includes(weekday) && hour >= hourFrom && hour < hourTo;
  });
}

// The starts of the buckets that fall in a heatmap cell: the cell's weekday and its block's slots in the zone.
export function matchingStarts(buckets, cell, blocks, zone) {
  const span = blocks[cell.block];
  const starts = new Set();
  if (span === undefined) return starts;
  for (const bucket of buckets) {
    const { weekday, slot } = slotOf(bucket.start, zone);
    if (weekday === cell.weekday && slot >= span.startSlot && slot < span.endSlot) starts.add(bucket.start);
  }
  return starts;
}

// The cell when its block is one of the template's blocks, else null. A cell from an older template may name a block
// the current one does not have.
export function activeCell(cell, blocks) {
  if (cell === null || cell.block >= blocks.length) return null;
  return cell;
}

// The range a boundary may move in, as cut slots: above its lower neighbour (or 00:15) and below its upper one (or
// 23:45). Cuts are strictly increasing, so the range is never empty.
export function cutBounds(cuts, index) {
  const low = index === 0 ? 1 : cuts[index - 1] + 1;
  const high = index === cuts.length - 1 ? SLOTS - 1 : cuts[index + 1] - 1;
  return { low, high };
}

// The slot a boundary moves to, kept inside its bounds.
export function clampCut(cuts, index, raw) {
  const { low, high } = cutBounds(cuts, index);
  return Math.min(high, Math.max(low, raw));
}

// The slot a boundary moves to for a key: ArrowLeft and ArrowRight move one quarter-hour, Home and End go to the
// bounds. Null for any other key, so the caller leaves it alone.
export function keyCut(cuts, index, key) {
  const { low, high } = cutBounds(cuts, index);
  const current = cuts[index];
  if (key === 'ArrowLeft') return clampCut(cuts, index, current - 1);
  if (key === 'ArrowRight') return clampCut(cuts, index, current + 1);
  if (key === 'Home') return low;
  if (key === 'End') return high;
  return null;
}
