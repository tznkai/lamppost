// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// fetch wrappers for the four JSON routes. Each returns the parsed body or throws with the HTTP status.

async function getJson(url) {
  const response = await fetch(url, { headers: { Accept: 'application/json' }, cache: 'no-store' });
  if (!response.ok) {
    throw new Error(`request failed with status ${response.status}`);
  }
  return response.json();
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
