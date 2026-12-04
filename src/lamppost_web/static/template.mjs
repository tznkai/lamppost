// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The heatmap block template, as lamppost.stats.template defines it: the same grammar, the same rule names on errors,
// and the same canonical form. Pure. Digits are 0-9 and whitespace is ASCII only, on both sides.

export const SLOTS = 96;
export const DEFAULT_HEATMAP_BLOCKS = '02:00,08:00,15:00-24:00/15m';
const DAY_MINUTES = 1440;
// ASCII whitespace only, as the core strips: JS trim() also removes NBSP, BOM and the Unicode separators.
const ASCII_WHITESPACE = /^[ \t\n\r\f\v]+|[ \t\n\r\f\v]+$/g;

function trimAscii(text) {
  return text.replace(ASCII_WHITESPACE, '');
}

const BOUNDARY = /^([0-9]{2}):([0-9]{2})$/;
const RANGE = /^([0-9]{2}:[0-9]{2})-([0-9]{2}:[0-9]{2})\/([0-9]+)m$/;

export class TemplateError extends Error {
  // rule: "malformed" | "off_quarter_hour" | "not_increasing" | "bad_step"
  constructor(rule) {
    super(rule);
    this.name = 'TemplateError';
    this.rule = rule;
  }
}

function minutesOf(text, allowEnd = false) {
  const match = BOUNDARY.exec(text);
  if (match === null) throw new TemplateError('malformed');
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  const isDayEnd = allowEnd && hour === 24 && minute === 0;
  if (minute > 59 || (hour > 23 && !isDayEnd)) throw new TemplateError('malformed');
  return hour * 60 + minute;
}

function quarter(minutes) {
  if (minutes % 15 !== 0) throw new TemplateError('off_quarter_hour');
}

// The boundaries one entry adds, in minutes after midnight.
function entryMinutes(entry) {
  const ranged = RANGE.exec(entry);
  if (ranged !== null) {
    const start = minutesOf(ranged[1]);
    const end = minutesOf(ranged[2], true);
    quarter(start);
    quarter(end);
    const step = Number(ranged[3]);
    if (step <= 0 || step % 15 !== 0) throw new TemplateError('bad_step');
    if (end <= start) throw new TemplateError('not_increasing');
    if ((end - start) % step !== 0) throw new TemplateError('bad_step');
    // Midnight is implicit: a range may start at 00:00, and that instant adds no boundary.
    const out = [];
    for (let minute = start; minute <= end; minute += step) {
      if (minute > 0 && minute < DAY_MINUTES) out.push(minute);
    }
    return out;
  }
  if (!BOUNDARY.test(entry)) throw new TemplateError('malformed');
  const single = minutesOf(entry);
  quarter(single);
  return [single];
}

// The blocks of a template, as {startSlot, endSlot} (start inclusive, end exclusive). Throws TemplateError.
export function parseTemplate(text) {
  if (trimAscii(text) === '') return [{ startSlot: 0, endSlot: SLOTS }];
  const minutes = [];
  for (const raw of text.split(',')) {
    const entry = trimAscii(raw);
    if (entry === '') throw new TemplateError('malformed');
    minutes.push(...entryMinutes(entry));
  }
  let previous = 0;
  for (const minute of minutes) {
    if (minute <= previous) throw new TemplateError('not_increasing');
    previous = minute;
  }
  const cuts = minutes.map((minute) => minute / 15);
  const starts = [0, ...cuts];
  const ends = [...cuts, SLOTS];
  return starts.map((startSlot, index) => ({ startSlot, endSlot: ends[index] }));
}

// The clock time of a slot, HH:MM. Slot 96 is the end of the day, written 24:00.
export function slotLabel(slot) {
  const minutes = slot * 15;
  const pad = (value) => String(value).padStart(2, '0');
  return `${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
}

// The canonical form. A run of three or more equal-width blocks becomes one range, so the result parses back to the
// same blocks. A run that reaches the end of the day is written up to 24:00. A range may start at 00:00, so a run from
// midnight is written from 00:00; a plain midnight boundary is never written, since midnight is implicit.
export function formatTemplate(blocks) {
  const entries = [];
  let index = 0;
  while (index < blocks.length) {
    const block = blocks[index];
    const width = block.endSlot - block.startSlot;
    let run = 1;
    while (index + run < blocks.length
      && blocks[index + run].endSlot - blocks[index + run].startSlot === width) {
      run += 1;
    }
    if (run >= 3) {
      let last = block.startSlot + (run - 1) * width;
      if (blocks[index + run - 1].endSlot === SLOTS) last = SLOTS; // a run that reaches the end of the day
      entries.push(`${slotLabel(block.startSlot)}-${slotLabel(last)}/${width * 15}m`);
    } else {
      for (let k = 0; k < run; k += 1) {
        const slot = block.startSlot + k * width;
        if (slot > 0) entries.push(slotLabel(slot));
      }
    }
    index += run;
  }
  return entries.join(',');
}

// Count-weighted mean per block: slots is 7 rows of 96 cells, each {sum, n} or null. A block with no data is null.
export function reblock(slots, blocks) {
  return slots.map((row) => blocks.map((blockSpan) => {
    let total = 0;
    let count = 0;
    for (let slot = blockSpan.startSlot; slot < blockSpan.endSlot; slot += 1) {
      const cell = row[slot];
      if (cell) {
        total += cell.sum;
        count += cell.n;
      }
    }
    return count ? total / count : null;
  }));
}
