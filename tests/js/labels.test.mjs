// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Node tests for labels.mjs: the time label formatter, which builds one Intl formatter per zone, and the escape that
// keeps a server title from being read as rich-text markup.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { escapeRichText, formatTime, labelFormatter } from '../../src/lamppost_web/static/labels.mjs';

// The rich-text pattern ECharts 6.1.0 applies to a tooltip string (zrender's STYLE_REG).
const RICH_PATTERN = /\{([a-zA-Z0-9_]+)\|([^}]*)\}/g;
const ZERO_WIDTH = /\u200b/g;

test('one formatter is reused for every call in a zone', () => {
  assert.equal(labelFormatter('UTC'), labelFormatter('UTC'));
  assert.notEqual(labelFormatter('UTC'), labelFormatter('Europe/Berlin'));
});

test('formatTime builds at most one Intl formatter for a zone, however many labels it formats', () => {
  const RealFormat = Intl.DateTimeFormat;
  let built = 0;
  Intl.DateTimeFormat = function CountingFormat(...args) {
    built += 1;
    return new RealFormat(...args);
  };
  try {
    for (let index = 0; index < 5000; index += 1) formatTime(1800000000000 + index * 60000, 'Pacific/Chatham');
  } finally {
    Intl.DateTimeFormat = RealFormat;
  }
  assert.ok(built <= 1, `built ${built} formatters`);
});

test('formatTime gives the same text as a formatter built with the same options', () => {
  const ms = Date.UTC(2026, 11, 7, 13, 15);
  const direct = new Intl.DateTimeFormat(undefined, {
    timeZone: 'Europe/Berlin', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).format(new Date(ms));
  assert.equal(formatTime(ms, 'Europe/Berlin'), direct);
});

test('the label formatter uses the viewer\'s locale and its clock, not a fixed one', () => {
  const options = labelFormatter('America/New_York').resolvedOptions();
  const viewer = new Intl.DateTimeFormat().resolvedOptions();
  assert.equal(options.locale, viewer.locale);
  assert.equal(options.hourCycle, new Intl.DateTimeFormat(undefined, { hour: '2-digit' }).resolvedOptions().hourCycle);
});

test('escapeRichText leaves a plain title as it is', () => {
  assert.equal(escapeRichText('Smoke Alpha Title'), 'Smoke Alpha Title');
});

test('escapeRichText keeps a brace or bar title from matching the rich-text pattern', () => {
  for (const title of ['{bold|Venue}', 'a | b', 'x}', '{', 'Venue {red|x}']) {
    const escaped = escapeRichText(title);
    assert.equal(RICH_PATTERN.test(escaped), false, title);
    RICH_PATTERN.lastIndex = 0;
  }
});

test('escapeRichText changes nothing visible: removing its zero-width marks gives the title back', () => {
  for (const title of ['{bold|Venue}', 'a | b', 'Venue {red|x}', 'plain']) {
    assert.equal(escapeRichText(title).replace(ZERO_WIDTH, ''), title);
  }
});
