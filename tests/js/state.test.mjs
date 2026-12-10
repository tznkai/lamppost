// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for state.mjs: the hash round trip (AC6.8) and the fallback to defaults for anything invalid.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  applyPatch, decodeState, defaultState, encodeState, wholeSpan,
} from '../../src/lamppost_web/static/state.mjs';

const FULL = {
  servers: [3, 17],
  kind: 'minecraft',
  from: 1800000000,
  to: 1800600000,
  weekdays: [0, 2, 4],
  hourFrom: 8,
  hourTo: 23,
  metric: 'max',
  source: 'buckets',
  template: '02:00,08:00,15:00-24:00/15m',
  range: [1800100000, 1800200000],
  cell: { weekday: 3, block: 5 },
};

test('a full state survives the hash round trip', () => {
  assert.deepEqual(decodeState(encodeState(FULL)), FULL);
});

test('the encoded hash starts with a hash mark and carries no leading question mark', () => {
  const hash = encodeState(FULL);
  assert.ok(hash.startsWith('#'));
  assert.ok(!hash.startsWith('#?'));
});

test('the default state round trips too', () => {
  assert.deepEqual(decodeState(encodeState(defaultState())), defaultState());
});

test('a hash with or without its leading mark decodes the same', () => {
  const hash = encodeState(FULL);
  assert.deepEqual(decodeState(hash.slice(1)), decodeState(hash));
});

test('a garbage hash gives the defaults', () => {
  assert.deepEqual(decodeState('#%ZZ%%'), defaultState());
  assert.deepEqual(decodeState(''), defaultState());
  assert.deepEqual(decodeState('#'), defaultState());
});

test('invalid fields fall back to their own defaults and keep the valid ones', () => {
  const state = decodeState('#m=bogus&src=nowhere&s=1,x&hf=9&ht=3&wd=0,0&tpl=08:10&k=Mine%20Craft');
  assert.equal(state.metric, defaultState().metric);
  assert.equal(state.source, defaultState().source);
  assert.deepEqual(state.servers, []);
  assert.equal(state.hourFrom, defaultState().hourFrom);
  assert.equal(state.hourTo, defaultState().hourTo);
  assert.deepEqual(state.weekdays, defaultState().weekdays);
  assert.equal(state.template, null);
  assert.equal(state.kind, '');
});

test('a valid kind and servers list are kept', () => {
  const state = decodeState('#k=minecraft&s=4,5');
  assert.equal(state.kind, 'minecraft');
  assert.deepEqual(state.servers, [4, 5]);
});

test('a range whose start is not before its end is dropped', () => {
  const state = decodeState('#f=200&t=100&r=500-400&c=9-x');
  assert.equal(state.from, null);
  assert.equal(state.to, null);
  assert.equal(state.range, null);
  assert.equal(state.cell, null);
});

test('a cell with a weekday outside 0 to 6 is dropped', () => {
  assert.equal(decodeState('#c=7-1').cell, null);
});

test('metric and source accept only their listed values', () => {
  for (const metric of ['mean', 'median', 'max', 'min']) {
    assert.equal(decodeState(`#m=${metric}`).metric, metric);
  }
  assert.equal(decodeState('#m=mode').metric, 'mean');
  assert.equal(decodeState('#src=grid').source, 'grid');
  assert.equal(decodeState('#src=both').source, 'grid');
});

test('an unparseable template falls back to the server default (null)', () => {
  assert.equal(decodeState('#tpl=00%3A00').template, null);
  assert.equal(decodeState('#tpl=02%3A00%2C08%3A00').template, '02:00,08:00');
});

test('the default template (null, the server default) round trips, and is not sent in the hash', () => {
  assert.equal(defaultState().template, null);
  assert.equal(new URLSearchParams(encodeState(defaultState()).slice(1)).has('tpl'), false);
  assert.equal(decodeState(encodeState(defaultState())).template, null);
});

test('an empty template (the whole-day block) is kept as an empty string, apart from the default', () => {
  const state = { ...defaultState(), template: '' };
  assert.equal(decodeState(encodeState(state)).template, '');
  assert.equal(decodeState('#tpl=').template, '');
});

test('a chosen start alone survives the hash round trip', () => {
  const state = { ...defaultState(), from: 1800000000 };
  assert.deepEqual(decodeState(encodeState(state)), state);
  assert.equal(decodeState('#f=1800000000').from, 1800000000);
  assert.equal(decodeState('#f=1800000000').to, null);
});

test('a chosen end alone survives the hash round trip', () => {
  const state = { ...defaultState(), to: 1800600000 };
  assert.deepEqual(decodeState(encodeState(state)), state);
  assert.equal(decodeState('#t=1800600000').to, 1800600000);
  assert.equal(decodeState('#t=1800600000').from, null);
});

test('a start and an end that are not in order are both dropped, while a valid one alone is kept', () => {
  const both = decodeState('#f=200&t=100');
  assert.equal(both.from, null);
  assert.equal(both.to, null);
  const onlyFrom = decodeState('#f=200&t=abc');
  assert.equal(onlyFrom.from, 200);
  assert.equal(onlyFrom.to, null);
});

test('an empty weekday selection round trips and stays empty', () => {
  const state = { ...defaultState(), weekdays: [] };
  assert.deepEqual(decodeState(encodeState(state)).weekdays, []);
  assert.deepEqual(decodeState('#wd=-').weekdays, []);
});

test('a blank weekday parameter still gives every day', () => {
  assert.deepEqual(decodeState('#wd=').weekdays, defaultState().weekdays);
});

test('a cell whose block is past the 96 possible blocks of a day is dropped', () => {
  assert.equal(decodeState('#c=0-999999').cell, null);
  assert.equal(decodeState('#c=0-96').cell, null);
  assert.deepEqual(decodeState('#c=0-95').cell, { weekday: 0, block: 95 });
});

test('applyPatch clears the zoom range when the start or the end changes', () => {
  const zoomed = { ...defaultState(), range: [100, 200] };
  assert.equal(applyPatch(zoomed, { from: 50 }).range, null);
  assert.equal(applyPatch(zoomed, { to: 300 }).range, null);
  const dated = { ...zoomed, from: 40, to: 300 };
  assert.equal(applyPatch(dated, { to: null }).range, null);
});

test('applyPatch keeps the zoom range for any other change, for a date set to its own value, and for an explicit range', () => {
  const zoomed = { ...defaultState(), range: [100, 200] };
  assert.deepEqual(applyPatch(zoomed, { metric: 'max' }).range, [100, 200]);
  assert.deepEqual(applyPatch(zoomed, { from: null }).range, [100, 200]);
  assert.deepEqual(applyPatch(zoomed, { to: null }).range, [100, 200]);
  assert.deepEqual(applyPatch(zoomed, { from: 50, range: [120, 150] }).range, [120, 150]);
});

test('a chart span is rounded to whole seconds, so the hash keeps it on reload', () => {
  const span = wholeSpan([1795452023.4320712, 1796345529.6]);
  assert.deepEqual(span, [1795452023, 1796345530]);
  const state = { ...defaultState(), range: span };
  assert.deepEqual(decodeState(encodeState(state)).range, span);
});

test('a span that rounds to nothing is dropped, and the hash keeps no range', () => {
  assert.equal(wholeSpan([100.2, 100.4]), null);
  assert.equal(wholeSpan([200.9, 100.1]), null);
});
