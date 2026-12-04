// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The bucket cache. It holds the buckets of one time window at a time: a load for a different window clears what was
// held, so a changed window never reuses buckets fetched for the old one, and an old window's responses are not kept
// for the life of the tab. A failed load is not kept, so the next one asks again.

export class BucketCache {
  constructor() {
    this.window = null;
    this.entries = new Map();
  }

  // The promise for the entry under key in the window, fetching it with fetcher() on the first load.
  load(windowKey, key, fetcher) {
    if (this.window !== windowKey) {
      this.window = windowKey;
      this.entries.clear();
    }
    if (!this.entries.has(key)) {
      const pending = fetcher().catch((problem) => {
        if (this.entries.get(key) === pending) this.entries.delete(key);
        throw problem;
      });
      this.entries.set(key, pending);
    }
    return this.entries.get(key);
  }
}
