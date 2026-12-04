// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for api.mjs: a failed request is a LoadError (network, status or body), and any other error stays itself.

import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';

import { fetchServers, LoadError } from '../../src/lamppost_web/static/api.mjs';

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
});

function respond(response) {
  globalThis.fetch = async () => response;
}

test('a successful JSON reply is returned parsed', async () => {
  respond(new Response(JSON.stringify([{ id: 1, title: 'A', kind: 'minecraft' }]), { status: 200 }));
  assert.deepEqual(await fetchServers(), [{ id: 1, title: 'A', kind: 'minecraft' }]);
});

test('an HTTP error status is a LoadError', async () => {
  respond(new Response('{}', { status: 404 }));
  await assert.rejects(fetchServers(), (problem) => problem instanceof LoadError);
});

test('a network failure is a LoadError', async () => {
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await assert.rejects(fetchServers(), (problem) => problem instanceof LoadError);
});

test('a reply that is not JSON is a LoadError', async () => {
  respond(new Response('not json', { status: 200 }));
  await assert.rejects(fetchServers(), (problem) => problem instanceof LoadError);
});
