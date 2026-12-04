// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The page state, kept in the URL hash. encodeState writes every field; decodeState reads each field on its own and
// falls back to that field's default when it is missing or invalid, so a damaged hash still gives a usable page.

import { parseTemplate, SLOTS } from './template.mjs';

const METRICS = ['mean', 'median', 'max', 'min'];
const SOURCES = ['grid', 'buckets'];
const KIND = /^[a-z0-9_-]{0,32}$/;
const DIGITS = /^[0-9]{1,12}$/;
const MAX_TIME = 1e12;
// The hash's marker for an empty weekday selection. A blank value means every day, so the empty set needs its own.
const NO_WEEKDAYS = '-';

export const WINDOW_S = 14 * 86400;

export function defaultState() {
  return {
    servers: [],          // server ids; empty means every server of the chosen kind
    kind: '',             // a game kind, or '' for any
    from: null,           // epoch seconds; null means the last 14 days
    to: null,
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    hourFrom: 0,          // local hours, 0 to 24, with hourFrom < hourTo
    hourTo: 24,
    metric: 'mean',
    source: 'grid',       // the long-term grid, or the two-week buckets
    template: null,       // null is the server's STATS_HEATMAP_BLOCKS, from /api/config; '' is the whole-day block
    range: null,          // a brushed or zoomed span [from, to] in epoch seconds, or null
    cell: null,           // a heatmap cell {weekday, block}, or null
  };
}

// The buckets' window [from, to] in epoch seconds. The end is the chosen end, or the anchor (the moment the page
// loaded), so the same state asks for the same buckets for as long as the page is open. A chosen start that is not
// before the end is ignored, so the window is never inverted (the server answers an inverted window with a 400).
export function windowOf(state, anchor) {
  const to = state.to ?? anchor;
  const from = Number.isFinite(state.from) && state.from < to ? state.from : to - WINDOW_S;
  return [Math.max(from, to - WINDOW_S), to];
}

// The state after a patch. A change of the start or the end clears the zoom range, which was set on the old window.
export function applyPatch(state, patch) {
  const next = { ...state, ...patch };
  const dateChanged = (key) => patch[key] !== undefined && patch[key] !== state[key];
  if (patch.range === undefined && (dateChanged('from') || dateChanged('to'))) next.range = null;
  return next;
}

const join = (values) => values.join(',');

export function encodeState(state) {
  const params = new URLSearchParams();
  params.set('s', join(state.servers));
  params.set('k', state.kind);
  params.set('f', state.from === null ? '' : String(state.from));
  params.set('t', state.to === null ? '' : String(state.to));
  params.set('wd', state.weekdays.length === 0 ? NO_WEEKDAYS : join(state.weekdays));
  params.set('hf', String(state.hourFrom));
  params.set('ht', String(state.hourTo));
  params.set('m', state.metric);
  params.set('src', state.source);
  if (state.template !== null) params.set('tpl', state.template);
  params.set('r', state.range === null ? '' : join(state.range));
  params.set('c', state.cell === null ? '' : `${state.cell.weekday}-${state.cell.block}`);
  return `#${params.toString()}`;
}

function integers(text, min, max) {
  if (text === '') return null;
  const values = [];
  for (const token of text.split(',')) {
    if (!DIGITS.test(token)) return null;
    const value = Number(token);
    if (value < min || value > max) return null;
    values.push(value);
  }
  return values;
}

function readServers(text) {
  return integers(text, 0, MAX_TIME) ?? [];
}

function readWeekdays(text) {
  if (text === NO_WEEKDAYS) return [];
  const values = integers(text, 0, 6);
  if (values === null || values.length === 0 || new Set(values).size !== values.length) {
    return defaultState().weekdays;
  }
  return values;
}

function readHour(text, fallback) {
  const values = integers(text, 0, 24);
  return values === null || values.length !== 1 ? fallback : values[0];
}

// One epoch-seconds value, or null when the text is empty or holds anything but one valid number.
function readInstant(text) {
  const values = integers(text, 0, MAX_TIME);
  return values === null || values.length !== 1 ? null : values[0];
}

function readSpan(text) {
  const values = integers(text, 0, MAX_TIME);
  if (values === null || values.length !== 2 || values[0] >= values[1]) return null;
  return values;
}

// A cell's weekday is 0 to 6, and its block is one of the at most 96 blocks of a day (a block is at least one slot).
function readCell(text) {
  const match = /^([0-9]{1,2})-([0-9]{1,12})$/.exec(text);
  if (match === null) return null;
  const weekday = Number(match[1]);
  const block = Number(match[2]);
  return weekday > 6 || block > SLOTS - 1 ? null : { weekday, block };
}

// The template text when it parses, or null (the server default) when it does not.
function readTemplate(text) {
  try {
    parseTemplate(text);
    return text;
  } catch {
    return null;
  }
}

// A span in whole epoch seconds, as the hash holds it, or null when the rounded span is empty. The chart reports
// fractional seconds; the hash holds only whole ones, so a reloaded page keeps the range.
export function wholeSpan(span) {
  const [from, to] = span.map((value) => Math.round(value));
  return from < to ? [from, to] : null;
}

export function decodeState(hash) {
  const state = defaultState();
  const params = new URLSearchParams(hash.replace(/^#/, ''));
  const get = (key) => params.get(key) ?? '';
  // The start and the end are read on their own. Only when both are set must the start come before the end.
  const from = readInstant(get('f'));
  const to = readInstant(get('t'));
  if (from === null || to === null || from < to) {
    state.from = from;
    state.to = to;
  }
  if (KIND.test(get('k'))) state.kind = get('k');
  state.servers = readServers(get('s'));
  state.weekdays = readWeekdays(get('wd'));
  state.hourFrom = readHour(get('hf'), state.hourFrom);
  state.hourTo = readHour(get('ht'), state.hourTo);
  if (state.hourFrom >= state.hourTo) {
    state.hourFrom = 0;
    state.hourTo = 24;
  }
  if (METRICS.includes(get('m'))) state.metric = get('m');
  if (SOURCES.includes(get('src'))) state.source = get('src');
  state.template = params.has('tpl') ? readTemplate(get('tpl')) : null;
  state.range = readSpan(get('r'));
  state.cell = readCell(get('c'));
  return state;
}
