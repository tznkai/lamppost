// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for state.mjs: the hash round trip (AC6.8) and the fallback to defaults for anything invalid.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { decodeState, defaultState, encodeState, wholeSpan } from '../../src/lamppost_web/static/state.mjs';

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
  assert.equal(state.template, '');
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

test('an unparseable template falls back to the empty default', () => {
  assert.equal(decodeState('#tpl=00%3A00').template, '');
  assert.equal(decodeState('#tpl=02%3A00%2C08%3A00').template, '02:00,08:00');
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
