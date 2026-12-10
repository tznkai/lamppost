// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// fetch wrappers for the four JSON routes. Each returns the parsed body. A request that fails for any reason the page
// can show (the network, an HTTP status, a body that is not JSON) rejects with a LoadError; any other error is not
// one, so a bug in the page is not reported as a failed request.

export class LoadError extends Error {
  constructor(message) {
    super(message);
    this.name = 'LoadError';
  }
}

async function getJson(url) {
  let response;
  try {
    response = await fetch(url, { headers: { Accept: 'application/json' }, cache: 'no-store' });
  } catch {
    throw new LoadError('the request did not reach the server');
  }
  if (!response.ok) {
    throw new LoadError(`request failed with status ${response.status}`);
  }
  try {
    return await response.json();
  } catch {
    throw new LoadError('the reply was not JSON');
  }
}

export function fetchServers() {
  return getJson('/api/servers');
}

export function fetchBuckets(server, from, to) {
  const query = new URLSearchParams({ server: String(server), from: String(from), to: String(to) });
  return getJson(`/api/buckets?${query.toString()}`);
}

export function fetchGrid(server) {
  return getJson(`/api/grid?${new URLSearchParams({ server: String(server) }).toString()}`);
}

export function fetchConfig() {
  return getJson('/api/config');
}
