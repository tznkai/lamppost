// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The filter controls. Each control reports its change as a state patch; render() writes the state back into the
// controls, and setting a control's value does not fire its change event. Server titles are set as text only.

const METRIC_IDS = ['mean', 'median', 'max', 'min'];

export class FilterPanel {
  constructor(doc, { onChange }) {
    this.doc = doc;
    this.onChange = onChange;
    this.servers = [];
    this.kindSelect = doc.getElementById('kind');
    this.serverSelect = doc.getElementById('servers');
    this.fromInput = doc.getElementById('from');
    this.toInput = doc.getElementById('to');
    this.hourFrom = doc.getElementById('hour-from');
    this.hourTo = doc.getElementById('hour-to');
    this.metricSelect = doc.getElementById('metric');
    this.sourceSelect = doc.getElementById('source');
    this.weekdayBoxes = [0, 1, 2, 3, 4, 5, 6].map((day) => doc.querySelector(`[data-testid="weekday-${day}"]`));

    this.kindSelect.addEventListener('change', () => this.handleKind());
    this.serverSelect.addEventListener('change', () => this.handleServers());
    this.fromInput.addEventListener('change', () => this.onChange({ from: dayStart(this.fromInput.value) }));
    this.toInput.addEventListener('change', () => this.onChange({ to: dayEnd(this.toInput.value) }));
    this.hourFrom.addEventListener('change', () => this.handleHours('from'));
    this.hourTo.addEventListener('change', () => this.handleHours('to'));
    this.metricSelect.addEventListener('change', () => this.onChange({ metric: this.metricSelect.value }));
    this.sourceSelect.addEventListener('change', () => this.onChange({ source: this.sourceSelect.value }));
    this.weekdayBoxes.forEach((box) => box.addEventListener('change', () => this.handleWeekdays()));
  }

  // The servers the page knows about: [{id, title, kind}] from /api/servers.
  setServers(servers) {
    this.servers = servers;
    const kinds = [...new Set(servers.map((server) => server.kind).filter((kind) => kind !== ''))].sort();
    this.kindSelect.replaceChildren(this.option('', 'Any'), ...kinds.map((kind) => this.option(kind, kind)));
  }

  option(value, text) {
    const element = this.doc.createElement('option');
    element.value = value;
    element.textContent = text;
    return element;
  }

  // The servers of a kind ('' is any kind), as options; the selected ids are marked.
  renderServers(selectedIds, kind) {
    const visible = this.servers.filter((server) => kind === '' || server.kind === kind);
    this.serverSelect.replaceChildren(...visible.map((server) => {
      const element = this.option(String(server.id), server.title);
      element.selected = selectedIds.includes(server.id);
      return element;
    }));
  }

  handleKind() {
    const kind = this.kindSelect.value;
    const kept = this.selectedIds().filter((id) => this.servers.some((server) => server.id === id
      && (kind === '' || server.kind === kind)));
    this.onChange({ kind, servers: kept });
  }

  handleServers() {
    this.onChange({ servers: this.selectedIds() });
  }

  // The hour range keeps hourFrom below hourTo: the end that was not moved gives way.
  handleHours(moved) {
    let from = Number(this.hourFrom.value);
    let to = Number(this.hourTo.value);
    if (from >= to) {
      if (moved === 'from') {
        to = from + 1;
      } else {
        from = to - 1;
      }
    }
    this.hourFrom.value = String(from);
    this.hourTo.value = String(to);
    this.onChange({ hourFrom: from, hourTo: to });
  }

  handleWeekdays() {
    const weekdays = this.weekdayBoxes.flatMap((box, day) => (box.checked ? [day] : []));
    this.onChange({ weekdays });
  }

  selectedIds() {
    return [...this.serverSelect.selectedOptions].map((option) => Number(option.value));
  }

  // Writes the state into the controls. The server list shows the servers in use: the chosen ones, or every server
  // of the kind when none is chosen.
  render(state) {
    this.kindSelect.value = state.kind;
    const inUse = state.servers.length > 0
      ? state.servers
      : this.servers.filter((server) => state.kind === '' || server.kind === state.kind).map((server) => server.id);
    this.renderServers(inUse, state.kind);
    this.fromInput.value = state.from === null ? '' : utcDay(state.from);
    this.toInput.value = state.to === null ? '' : utcDay(state.to - 1);
    this.weekdayBoxes.forEach((box, day) => { box.checked = state.weekdays.includes(day); });
    this.hourFrom.value = String(state.hourFrom);
    this.hourTo.value = String(state.hourTo);
    this.metricSelect.value = METRIC_IDS.includes(state.metric) ? state.metric : 'mean';
    this.sourceSelect.value = state.source;
  }

  // The date inputs take a UTC day; the earliest and latest days are the last 14 days.
  setDateLimits(nowSeconds) {
    this.fromInput.min = utcDay(nowSeconds - 14 * 86400);
    this.fromInput.max = utcDay(nowSeconds);
    this.toInput.min = utcDay(nowSeconds - 14 * 86400);
    this.toInput.max = utcDay(nowSeconds);
  }
}

// A UTC day (YYYY-MM-DD) as epoch seconds at its start, or null for an empty value.
function dayStart(value) {
  if (value === '') return null;
  return Date.parse(`${value}T00:00:00Z`) / 1000;
}

// The end of a UTC day, exclusive, as epoch seconds.
function dayEnd(value) {
  if (value === '') return null;
  return dayStart(value) + 86400;
}

function utcDay(seconds) {
  return new Date(seconds * 1000).toISOString().slice(0, 10);
}
