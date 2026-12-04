// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The players-over-time chart: one metric line per selected server, a stacked min-max band behind it, gaps left open,
// a brush and a slider zoom on the time axis, and the buckets of a selected heatmap cell marked.
// The canvas renderer and rich-text tooltips keep it free of inline styles, which the CSP forbids.

import * as echarts from '/static/vendor/echarts.esm.min.mjs';
import { escapeRichText, formatTime } from './labels.mjs';
import { band, STEP_S, toSeries } from './series.mjs';

// The chart's layout in pixels, from its edges. The smoke check places its mouse from these, so they are exported.
// The zoom slider spans the grid's width; the brush icon is the first of the two toolbox icons, at the right.
export const CHART_LAYOUT = {
  grid: { left: 64, right: 24, top: 44, bottom: 96 },
  slider: { height: 24, bottom: 16 },
  toolbox: { right: 24, top: 8, itemSize: 16, itemGap: 10 },
};

export class TimeSeriesChart {
  constructor(element, { zone, onRange }) {
    this.zone = zone;
    this.onRange = onRange;
    this.domain = [0, 1];
    this.chart = echarts.init(element, null, { renderer: 'canvas' });
    this.chart.on('brushEnd', (params) => this.handleBrush(params));
    this.chart.on('datazoom', (params) => this.handleZoom(params));
    window.addEventListener('resize', () => this.chart.resize());
  }

  handleBrush(params) {
    const area = params.areas && params.areas[0];
    if (!area || !area.coordRange) return;
    const [a, b] = area.coordRange;
    this.onRange([Math.min(a, b) / 1000, Math.max(a, b) / 1000]);
  }

  handleZoom(params) {
    const zoom = params.batch ? params.batch[0] : params;
    if (typeof zoom.start !== 'number' || typeof zoom.end !== 'number') return;
    const [from, to] = this.domain;
    const span = to - from;
    const start = from + (span * zoom.start) / 100;
    const end = from + (span * zoom.end) / 100;
    if (end - start < STEP_S) return;
    this.onRange([start, end]);
  }

  // servers: [{title, buckets}]; highlight: a Set of bucket starts to mark, or null.
  update({ servers, metric, domain, range, highlight }) {
    this.domain = domain;
    const zone = this.zone;
    const areas = highlight ? [...highlight].sort((a, b) => a - b)
      .map((start) => [{ xAxis: start * 1000 }, { xAxis: (start + STEP_S) * 1000 }]) : [];
    const series = [];
    servers.forEach((server, index) => {
      const stack = `band-${index}`;
      const points = toSeries(server.buckets, metric, { from: domain[0], to: domain[1] })
        .map(([ts, value]) => [ts * 1000, value]);
      const bands = band(server.buckets, { from: domain[0], to: domain[1] });
      const spreadPoints = highlight
        ? bands.spread.map(([ts, value]) => [ts * 1000, highlight.has(ts) ? value : null])
        : bands.spread.map(([ts, value]) => [ts * 1000, value]);
      series.push({
        name: server.title, type: 'line', showSymbol: false, connectNulls: false, data: points,
        markArea: { silent: true, data: index === 0 ? areas : [] },
      });
      series.push({
        name: `${server.title} min`, type: 'line', stack, showSymbol: false, connectNulls: false,
        lineStyle: { opacity: 0 }, silent: true, tooltip: { show: false },
        data: bands.base.map(([ts, value]) => [ts * 1000, value]),
      });
      series.push({
        name: `${server.title} band`, type: 'line', stack, showSymbol: false, connectNulls: false,
        lineStyle: { opacity: 0 }, areaStyle: { opacity: 0.18 }, silent: true, tooltip: { show: false },
        data: spreadPoints,
      });
    });
    const zoomStart = range ? [range[0] * 1000, range[1] * 1000] : [domain[0] * 1000, domain[1] * 1000];
    this.chart.setOption({
      animation: false,
      tooltip: {
        trigger: 'axis',
        renderMode: 'richText',
        formatter: (items) => {
          const lines = items.filter((item) => item.value && item.value[1] !== null && item.value[1] !== undefined)
            .map((item) => `${escapeRichText(item.seriesName)}: ${item.value[1]}`);
          const time = items.length ? formatTime(items[0].value[0], zone) : '';
          return [time, ...lines].join('\n');
        },
      },
      grid: { ...CHART_LAYOUT.grid },
      toolbox: {
        ...CHART_LAYOUT.toolbox,
        feature: { brush: { type: ['lineX', 'clear'] }, restore: {} },
      },
      brush: { xAxisIndex: 0 },
      xAxis: {
        type: 'time',
        min: domain[0] * 1000,
        max: domain[1] * 1000,
        axisLabel: { formatter: (value) => formatTime(value, zone) },
      },
      yAxis: { type: 'value', name: 'players', minInterval: 1 },
      dataZoom: [
        {
          type: 'slider', xAxisIndex: 0, startValue: zoomStart[0], endValue: zoomStart[1],
          left: CHART_LAYOUT.grid.left, right: CHART_LAYOUT.grid.right,
          height: CHART_LAYOUT.slider.height, bottom: CHART_LAYOUT.slider.bottom,
        },
        { type: 'inside', xAxisIndex: 0, startValue: zoomStart[0], endValue: zoomStart[1] },
      ],
      series,
    }, { notMerge: true });
  }
}
