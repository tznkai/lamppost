// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// Text for the time-series chart: a time label in the session zone, and a server title made safe for a rich-text
// tooltip. Pure apart from Intl, which is built once per zone.

const formatters = new Map();

// One formatter per zone. Building one is slow, and an axis label or a tooltip line asks for many. The locale is the
// viewer's own (undefined), so the date order and the 12- or 24-hour clock follow the browser's settings.
export function labelFormatter(zone) {
  let format = formatters.get(zone);
  if (format === undefined) {
    format = new Intl.DateTimeFormat(undefined, {
      timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    });
    formatters.set(zone, format);
  }
  return format;
}

// A time label in the zone, as plain text.
export function formatTime(ms, zone) {
  return labelFormatter(zone).format(new Date(ms));
}

// A zero-width space (U+200B), written as an escape. It goes after a brace, and before a bar or a closing brace, so
// the pattern ECharts reads as a rich-text style, {name|text}, can no longer match the title. The text shows as before.
const ZERO_WIDTH_SPACE = '\u200b';
const RICH_MARKS = { '{': `{${ZERO_WIDTH_SPACE}`, '|': `${ZERO_WIDTH_SPACE}|`, '}': `${ZERO_WIDTH_SPACE}}` };

export function escapeRichText(text) {
  return text.replace(/[{|}]/g, (mark) => RICH_MARKS[mark]);
}
