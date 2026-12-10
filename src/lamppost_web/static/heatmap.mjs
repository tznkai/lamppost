// SPDX-FileCopyrightText: 2026 K. Chen
// SPDX-License-Identifier: AGPL-3.0-or-later
// The typical-week heatmap: one rectangle per block and weekday, so blocks keep their own widths. The x axis is the
// day in quarter-hour slots (0 to 96), the y axis the weekdays, and a visualMap colours the means. A click reports the
// cell's weekday and block index, and a second click on the same cell clears it.

import * as echarts from '/static/vendor/echarts.esm.min.mjs';
import { cellsToRects } from './heatmap_data.mjs';
import { slotLabel } from './template.mjs';

const WEEKDAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

// The plot area in pixels from the element's edges. The smoke check places its mouse on a cell from these.
export const HEATMAP_GRID = { left: 52, right: 16, top: 16, bottom: 72 };

export class HeatmapChart {
  constructor(element, { onCell }) {
    this.onCell = onCell;
    this.selected = null;
    this.blocks = [];
    this.chart = echarts.init(element, null, { renderer: 'canvas' });
    this.chart.on('click', (params) => this.handleClick(params));
    window.addEventListener('resize', () => this.chart.resize());
  }

  handleClick(params) {
    if (params.seriesType !== 'custom' || !Array.isArray(params.data)) return;
    const [x0, , weekday] = params.data;
    const block = this.blocks.findIndex((span) => span.startSlot === x0);
    if (block < 0) return;
    const same = this.selected && this.selected.weekday === weekday && this.selected.block === block;
    this.onCell(same ? null : { weekday, block });
  }

  // blocks: the active template's blocks; cells: 7 rows of one mean per block, or null; selected: {weekday, block}.
  update({ blocks, cells, selected }) {
    this.blocks = blocks;
    this.selected = selected;
    const rects = cellsToRects(cells, blocks);
    const values = rects.map((rect) => rect[3]);
    const max = Math.max(0, ...values) || 1;
    const selectedRect = selected ? blocks[selected.block] : undefined;
    this.chart.setOption({
      animation: false,
      tooltip: {
        renderMode: 'richText',
        formatter: (params) => {
          const [x0, x1, weekday, value] = params.data;
          return `${WEEKDAY_NAMES[weekday]} ${slotLabel(x0)}-${slotLabel(x1)}\n${Number(value).toFixed(1)} players`;
        },
      },
      grid: { ...HEATMAP_GRID },
      xAxis: {
        type: 'value', min: 0, max: 96, interval: 8,
        axisLabel: { formatter: (value) => slotLabel(value) },
      },
      yAxis: { type: 'category', data: WEEKDAY_NAMES, inverse: true },
      visualMap: {
        type: 'continuous', dimension: 3, min: 0, max, orient: 'horizontal', left: 'center', bottom: 8,
        calculable: false, inRange: { color: ['#eef3fb', '#2e6fdb'] },
      },
      series: [{
        type: 'custom',
        renderItem: (params, api) => {
          const start = api.coord([api.value(0), api.value(2)]);
          const end = api.coord([api.value(1), api.value(2)]);
          const height = api.size([0, 1])[1];
          const isSelected = selectedRect !== undefined && selectedRect.startSlot === api.value(0)
            && selected.weekday === api.value(2);
          return {
            type: 'rect',
            shape: { x: start[0], y: start[1] - height / 2, width: end[0] - start[0], height: height - 2 },
            style: {
              fill: api.visual('color'),
              stroke: isSelected ? '#1d2330' : 'transparent',
              lineWidth: isSelected ? 2 : 0,
            },
          };
        },
        encode: { x: [0, 1], y: 2, tooltip: 3 },
        data: rects,
      }],
    }, { notMerge: true });
  }
}
