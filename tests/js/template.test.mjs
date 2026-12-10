// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for template.mjs: the grammar and rule names of lamppost.stats.template, the canonical form, and the
// block means (AC6.5 against the committed fixture, which the core computes).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { formatTemplate, parseTemplate, reblock, slotLabel, TemplateError } from '../../src/lamppost_web/static/template.mjs';

const FIXTURE = fileURLToPath(new URL('../fixtures/reblock_cases.json', import.meta.url));

const block = (startSlot, endSlot) => ({ startSlot, endSlot });

test('the default template gives 39 blocks in order', () => {
  const blocks = parseTemplate('02:00,08:00,15:00-24:00/15m');
  const expected = [block(0, 8), block(8, 32), block(32, 60)];
  for (let slot = 60; slot < 96; slot += 1) expected.push(block(slot, slot + 1));
  assert.deepEqual(blocks, expected);
  assert.equal(blocks.length, 39);
});

test('an empty template is one block for the whole day', () => {
  assert.deepEqual(parseTemplate(''), [block(0, 96)]);
  assert.deepEqual(parseTemplate('   '), [block(0, 96)]);
});

test('whitespace around entries is ignored', () => {
  assert.deepEqual(parseTemplate(' 02:00 ,  08:00 '), parseTemplate('02:00,08:00'));
});

test('a range ending at 09:00 adds its boundaries up to the end', () => {
  assert.deepEqual(parseTemplate('06:00-09:00/60m'), [
    block(0, 24), block(24, 28), block(28, 32), block(32, 36), block(36, 96),
  ]);
});

test('a range may start at midnight and gives hourly blocks', () => {
  const expected = [];
  for (let hour = 0; hour < 24; hour += 1) expected.push(block(4 * hour, 4 * hour + 4));
  assert.deepEqual(parseTemplate('00:00-24:00/60m'), expected);
});

test('a range starting at midnight adds only its boundaries after midnight', () => {
  assert.deepEqual(parseTemplate('00:00-06:00/60m,12:00'), [
    block(0, 4), block(4, 8), block(8, 12), block(12, 16), block(16, 20), block(20, 24),
    block(24, 48), block(48, 96),
  ]);
});

test('a range ending at 24:00 leaves the last block running to the end of the day', () => {
  const blocks = parseTemplate('18:00-24:00/30m');
  assert.deepEqual(blocks[0], block(0, 72));
  assert.deepEqual(blocks.at(-1), block(94, 96));
  assert.equal(blocks.length, 13);
});

test('a short range from midnight with a 15-minute step gives one block per quarter hour', () => {
  const blocks = parseTemplate('00:00-02:00/15m');
  assert.equal(blocks.length, 9);
  assert.deepEqual(blocks[0], block(0, 1));
  assert.deepEqual(blocks[7], block(7, 8));
  assert.deepEqual(blocks[8], block(8, 96));
});

const MALFORMED = [
  ['2:00', 'malformed'],
  ['abc', 'malformed'],
  ['24:00', 'malformed'],
  ['08:00,,15:00', 'malformed'],
  ['02:10', 'off_quarter_hour'],
  ['15:00-16:10/15m', 'off_quarter_hour'],
  ['08:00,02:00', 'not_increasing'],
  ['08:00,08:00', 'not_increasing'],
  ['00:00', 'not_increasing'],
  ['15:00-15:00/15m', 'not_increasing'],
  ['15:00-24:00/20m', 'bad_step'],
  ['15:00-16:00/45m', 'bad_step'],
  ['15:00-16:00/0m', 'bad_step'],
];

for (const [text, rule] of MALFORMED) {
  test(`bad template ${JSON.stringify(text)} throws ${rule}`, () => {
    assert.throws(
      () => parseTemplate(text),
      (error) => error instanceof TemplateError && error.rule === rule,
    );
  });
}

const ROUND_TRIPS = [
  '02:00,08:00,15:00-24:00/15m',
  '08:00',
  '00:15,12:00',
  '06:00-10:00/60m',
  '00:00-24:00/60m',
  '00:00-06:00/60m,12:00',
  '00:00-02:00/15m',
  '18:00-24:00/30m',
  '',
];

for (const text of ROUND_TRIPS) {
  test(`format round-trips ${JSON.stringify(text)} to the same blocks`, () => {
    const blocks = parseTemplate(text);
    assert.deepEqual(parseTemplate(formatTemplate(blocks)), blocks);
  });
}

test('format collapses three or more equal blocks into a range', () => {
  assert.equal(formatTemplate(parseTemplate('02:00,08:00,15:00-24:00/15m')), '02:00,08:00,15:00-24:00/15m');
});

test('format writes a run from midnight as a range from 00:00', () => {
  assert.equal(formatTemplate(parseTemplate('00:00-24:00/60m')), '00:00-24:00/60m');
  assert.equal(formatTemplate(parseTemplate('00:00-06:00/60m,12:00')), '00:00-05:00/60m,06:00,12:00');
});

test('format writes a run that reaches midnight as ending at 24:00', () => {
  assert.equal(formatTemplate(parseTemplate('18:00-24:00/30m')), '18:00-24:00/30m');
});

test('format never writes a plain midnight entry', () => {
  assert.equal(formatTemplate(parseTemplate('00:15,12:00')), '00:15,12:00');
  assert.equal(formatTemplate(parseTemplate('00:00-01:00/60m')), '01:00');
});

test('format writes a run shorter than three as plain boundaries', () => {
  assert.equal(formatTemplate(parseTemplate('06:00-08:00/60m')), '06:00,07:00,08:00');
});

test('reblock takes the count-weighted mean per block and gives null with no data', () => {
  const row = Array.from({ length: 96 }, () => null);
  row[0] = { sum: 2, n: 1 };
  row[1] = { sum: 3, n: 2 };
  const slots = [row, ...Array.from({ length: 6 }, () => Array.from({ length: 96 }, () => null))];
  const cells = reblock(slots, [block(0, 2), block(2, 4)]);
  assert.equal(cells[0][0], 5 / 3);
  assert.equal(cells[0][1], null);
  assert.equal(cells[1][0], null);
});

test('reblock gives the core block means for every committed fixture case (AC6.5)', () => {
  const cases = JSON.parse(readFileSync(FIXTURE, 'utf8'));
  assert.equal(cases.length, 10);
  for (const item of cases) {
    const slots = item.slots.map((row) => row.map((cell) => (cell === null ? null : { sum: cell[0], n: cell[1] })));
    const actual = reblock(slots, parseTemplate(item.template));
    assert.equal(actual.length, 7, item.template);
    actual.forEach((row, weekday) => {
      assert.equal(row.length, item.expected_cells[weekday].length, item.template);
      row.forEach((value, index) => {
        const want = item.expected_cells[weekday][index];
        if (want === null) {
          assert.equal(value, null, item.template);
        } else {
          assert.ok(Math.abs(value - want) <= 1e-9, `${item.template} row ${weekday} block ${index}`);
        }
      });
    });
  }
});

test('slotLabel gives the clock time of a slot, with 96 as the end of the day', () => {
  assert.equal(slotLabel(0), '00:00');
  assert.equal(slotLabel(57), '14:15');
  assert.equal(slotLabel(96), '24:00');
});

// The browser's parser follows the core's rules exactly: ASCII digits only, and ASCII whitespace only around entries.
for (const text of [
  '\u0660\u0668:00',          // Arabic-Indic digits in a boundary
  '00:00-02:00/\u0661\u0665m', // ... in a range step
  '\u001c08:00',              // FS: the core's str.strip() removed it, so the two sides must agree that it is malformed
  '08:00\u0085',              // NEL
  '\u00a008:00',              // NBSP: trim() would strip it
  '08:00\ufeff',              // BOM
  '\u2028',                   // a whitespace-only template with a non-ASCII separator is not the empty template
]) {
  test(`template ${JSON.stringify(text)} is malformed, as in the core`, () => {
    assert.throws(
      () => parseTemplate(text),
      (error) => error instanceof TemplateError && error.rule === 'malformed',
    );
  });
}

test('ASCII whitespace around entries is stripped, as in the core', () => {
  assert.deepEqual(parseTemplate('\t08:00\r\n,\f15:00\v'), parseTemplate('08:00,15:00'));
});

test('formatTemplate gives the canonical form the core gives for every fixture case', () => {
  const cases = JSON.parse(readFileSync(FIXTURE, 'utf8'));
  for (const item of cases) {
    assert.equal(formatTemplate(parseTemplate(item.template)), item.canonical, item.template);
  }
});
