// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for the bucket cache and the time window. The window is anchored once, so the same page state always asks
// for the same buckets, and the cache keeps only the entries of the current window.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { BucketCache } from '../../src/lamppost_web/static/cache.mjs';
import { defaultState, windowOf, WINDOW_S } from '../../src/lamppost_web/static/state.mjs';

const ANCHOR = 1800000000;

test('the default window is the 14 days before the anchor', () => {
  assert.deepEqual(windowOf(defaultState(), ANCHOR), [ANCHOR - WINDOW_S, ANCHOR]);
});

test('the default window does not move with the clock: the same anchor gives the same window later', () => {
  const first = windowOf(defaultState(), ANCHOR);
  const later = windowOf(defaultState(), ANCHOR);
  assert.deepEqual(first, later);
});

test('a chosen start inside the 14 days is kept, and one before them is clamped to 14 days', () => {
  const inside = { ...defaultState(), from: ANCHOR - 3 * 86400 };
  assert.deepEqual(windowOf(inside, ANCHOR), [ANCHOR - 3 * 86400, ANCHOR]);
  const before = { ...defaultState(), from: ANCHOR - 30 * 86400 };
  assert.deepEqual(windowOf(before, ANCHOR), [ANCHOR - WINDOW_S, ANCHOR]);
});

test('a chosen end is the window end, and the start stays 14 days before it', () => {
  const state = { ...defaultState(), to: ANCHOR - 86400 };
  assert.deepEqual(windowOf(state, ANCHOR), [ANCHOR - 86400 - WINDOW_S, ANCHOR - 86400]);
});

test('a chosen start after the anchor, with no end, is ignored: the window is 14 days before the anchor', () => {
  const state = { ...defaultState(), from: ANCHOR + 432000 };
  assert.deepEqual(windowOf(state, ANCHOR), [ANCHOR - WINDOW_S, ANCHOR]);
});

test('a chosen start after the chosen end is ignored: the window is 14 days before that end', () => {
  const state = { ...defaultState(), from: ANCHOR - 86400, to: ANCHOR - 2 * 86400 };
  assert.deepEqual(windowOf(state, ANCHOR), [ANCHOR - 2 * 86400 - WINDOW_S, ANCHOR - 2 * 86400]);
});

test('a load for the same window and id is fetched once', async () => {
  const cache = new BucketCache();
  let fetches = 0;
  const fetcher = async () => { fetches += 1; return ['rows']; };
  const first = await cache.load('1:2', '7', fetcher);
  const second = await cache.load('1:2', '7', fetcher);
  assert.deepEqual(first, ['rows']);
  assert.deepEqual(second, ['rows']);
  assert.equal(fetches, 1);
});

test('a new window clears the entries of the old one, so returning to it fetches again', async () => {
  const cache = new BucketCache();
  let fetches = 0;
  const fetcher = async () => { fetches += 1; return fetches; };
  await cache.load('1:2', '7', fetcher);
  await cache.load('3:4', '7', fetcher);
  assert.equal(fetches, 2);
  await cache.load('1:2', '7', fetcher);
  assert.equal(fetches, 3);
});

test('a failed load is not kept, so the next load asks again', async () => {
  const cache = new BucketCache();
  let attempts = 0;
  const fetcher = async () => {
    attempts += 1;
    if (attempts === 1) throw new Error('down');
    return 'ok';
  };
  await assert.rejects(cache.load('1:2', '7', fetcher), /down/);
  assert.equal(await cache.load('1:2', '7', fetcher), 'ok');
  assert.equal(attempts, 2);
});

test('the cache holds only the current window after a change: a second server stays until the window changes', async () => {
  const cache = new BucketCache();
  let fetches = 0;
  const fetcher = async () => { fetches += 1; return fetches; };
  await cache.load('1:2', '7', fetcher);
  await cache.load('1:2', '8', fetcher);
  await cache.load('1:2', '7', fetcher);
  assert.equal(fetches, 2);
  await cache.load('5:6', '7', fetcher);
  assert.equal(cache.entries.size, 1);
});
