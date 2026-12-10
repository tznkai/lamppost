// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Heatmap data: the two-week buckets folded into the weekday and quarter-hour grid, and the rectangles the custom
// series draws. Pure apart from Intl, which reads only the zone it is given.
//
// The fold mirrors lamppost.stats.sweep._fold: a bucket folds only when observed_s reaches FOLD_MIN_OBSERVED (450 s,
// half a bucket), its mean is added to the cell for its local weekday (Monday is 0) and quarter hour in the zone, and
// n counts it. A repeated local hour folds both occurrences, because each bucket start has its own instant. A skipped
// local hour has no bucket start that maps to it, so it folds nothing. The difference: the server folds each bucket
// once, when the sweep stores it, while this fold runs over the buckets the page asked for. Over the same buckets the
// two agree.

export const FOLD_MIN_OBSERVED_S = 450;
const WEEKDAYS = { Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5, Sun: 6 };
const SLOTS = 96;

export function emptyGrid() {
  return Array.from({ length: 7 }, () => Array.from({ length: SLOTS }, () => ({ sum: 0, n: 0 })));
}

// One formatter per zone: building a formatter is slow, and a grid or a filter reads thousands of buckets.
const slotFormatters = new Map();

function slotFormatter(zone) {
  let format = slotFormatters.get(zone);
  if (format === undefined) {
    format = new Intl.DateTimeFormat('en-US', {
      timeZone: zone, weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    });
    slotFormatters.set(zone, format);
  }
  return format;
}

// The local weekday (Monday is 0) and quarter-hour slot of an epoch-seconds instant in the zone.
export function slotOf(start, zone) {
  const format = slotFormatter(zone);
  const parts = {};
  for (const part of format.formatToParts(new Date(start * 1000))) parts[part.type] = part.value;
  return {
    weekday: WEEKDAYS[parts.weekday],
    slot: Number(parts.hour) * 4 + Math.floor(Number(parts.minute) / 15),
  };
}

export function gridFromBuckets(buckets, zone) {
  const grid = emptyGrid();
  for (const bucket of buckets) {
    if (bucket.observed_s < FOLD_MIN_OBSERVED_S) continue;
    const { weekday, slot } = slotOf(bucket.start, zone);
    const cell = grid[weekday][slot];
    cell.sum += bucket.mean;
    cell.n += 1;
  }
  return grid;
}

// Rectangles for the custom series: [x0, x1, weekday, value], one per block with a value. Null cells are left out,
// so the background shows through them.
export function cellsToRects(cells, blocks) {
  const rects = [];
  cells.forEach((row, weekday) => {
    row.forEach((value, index) => {
      if (value === null) return;
      rects.push([blocks[index].startSlot, blocks[index].endSlot, weekday, value]);
    });
  });
  return rects;
}
