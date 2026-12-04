// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The explorer page. It decodes the URL hash, loads the servers and the template default, and fetches each chosen
// server's buckets and grid. Every change goes through update(), which writes the hash and the body's data-state, then
// redraws the charts, the heatmap and the editor. A draw that is overtaken by a newer one changes nothing.

import { fetchBuckets, fetchConfig, fetchGrid, fetchServers } from './api.mjs';
import { TemplateEditor } from './editor.mjs';
import { bucketsInRange, combineGrids, filterBuckets, matchingStarts, maskGrid } from './explore.mjs';
import { FilterPanel } from './filters.mjs';
import { gridFromBuckets } from './heatmap_data.mjs';
import { HeatmapChart } from './heatmap.mjs';
import { decodeState, encodeState, wholeSpan } from './state.mjs';
import { parseTemplate, reblock } from './template.mjs';
import { TimeSeriesChart } from './timeseries.mjs';

const WINDOW_S = 14 * 86400;
const statusLine = document.querySelector('[data-testid="status"]');
const bucketCache = new Map();
const gridCache = new Map();

let state = decodeState(location.hash);
let config = null;
let servers = [];
let filters = null;
let timeseries = null;
let heatmap = null;
let editor = null;
let drawToken = 0;

function nowSeconds() {
  return Math.floor(Date.now() / 1000);
}

// The time window the buckets cover: the chosen days, or the last 14 days.
function timeWindow() {
  const to = state.to ?? nowSeconds();
  const from = state.from ?? to - WINDOW_S;
  return [Math.max(from, to - WINDOW_S), to];
}

// The servers in use: the chosen ones, or every server of the chosen kind when none is chosen.
function activeServers() {
  const pool = servers.filter((server) => state.kind === '' || server.kind === state.kind);
  return state.servers.length > 0 ? pool.filter((server) => state.servers.includes(server.id)) : pool;
}

function cached(cache, key, load) {
  if (!cache.has(key)) {
    const pending = load().catch((problem) => {
      cache.delete(key);
      throw problem;
    });
    cache.set(key, pending);
  }
  return cache.get(key);
}

function loadBuckets(id, from, to) {
  return cached(bucketCache, `${id}:${from}:${to}`, () => fetchBuckets(id, from, to));
}

function loadGrid(id) {
  return cached(gridCache, String(id), () => fetchGrid(id).then((body) => body.slots));
}

function persist() {
  try {
    history.replaceState(null, '', encodeState(state));
  } catch {
    // The hash is a convenience; the page works without it.
  }
  document.body.dataset.state = JSON.stringify(state);
}

async function update(patch) {
  state = { ...state, ...patch };
  persist();
  await draw();
}

async function draw() {
  const token = ++drawToken;
  filters.render(state);
  const chosen = activeServers();
  const [from, to] = timeWindow();
  try {
    const loaded = await Promise.all(chosen.map(async (server) => ({
      buckets: await loadBuckets(server.id, from, to),
      grid: await loadGrid(server.id),
    })));
    if (token !== drawToken) return;
    const templateText = state.template || config.blocks;
    editor.show(templateText);
    const blocks = parseTemplate(templateText);
    const grids = loaded.map((item) => (state.source === 'buckets'
      ? gridFromBuckets(bucketsInRange(item.buckets, state.range), config.zone)
      : item.grid));
    const combined = maskGrid(combineGrids(grids), state.weekdays, state.hourFrom, state.hourTo);
    heatmap.update({ blocks, cells: reblock(combined, blocks), selected: state.cell });
    const highlight = state.cell === null ? null : loaded.reduce((all, item) => {
      for (const start of matchingStarts(item.buckets, state.cell, blocks, config.zone)) all.add(start);
      return all;
    }, new Set());
    timeseries.update({
      servers: loaded.map((item, index) => ({
        title: chosen[index].title,
        buckets: filterBuckets(item.buckets, config.zone, state.weekdays, state.hourFrom, state.hourTo),
      })),
      metric: state.metric,
      domain: [from, to],
      range: state.range,
      highlight,
    });
    const points = loaded.reduce((total, item) => total + item.buckets.length, 0);
    statusLine.textContent = chosen.length === 0
      ? 'No servers match the filters.'
      : `${chosen.length} server${chosen.length === 1 ? '' : 's'}, ${points} buckets in view.`;
  } catch {
    if (token === drawToken) statusLine.textContent = 'The data could not be loaded. Try again.';
  }
}

async function start() {
  const [settings, serverList] = await Promise.all([fetchConfig(), fetchServers()]);
  config = settings;
  servers = serverList;
  filters = new FilterPanel(document, { onChange: (patch) => update(patch) });
  filters.setServers(servers);
  filters.setDateLimits(nowSeconds());
  timeseries = new TimeSeriesChart(document.getElementById('timeseries'), {
    zone: config.zone,
    onRange: (range) => update({ range: wholeSpan(range) }),
  });
  heatmap = new HeatmapChart(document.getElementById('heatmap'), {
    onCell: (cell) => update({ cell }),
  });
  editor = new TemplateEditor({
    input: document.getElementById('template'),
    error: document.getElementById('template-error'),
    track: document.getElementById('boundaries'),
    copy: document.querySelector('[data-testid="copy-template"]'),
    status: statusLine,
  }, { onTemplate: (text) => update({ template: text }) });
  document.querySelector('[data-testid="reset-range"]').addEventListener('click', () => update({ range: null }));
  document.querySelector('[data-testid="clear-cell"]').addEventListener('click', () => update({ cell: null }));
  await update({});
}

start().catch(() => {
  statusLine.textContent = 'The page could not start. Reload to try again.';
});
