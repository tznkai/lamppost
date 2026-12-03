# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The weekly heatmap as PNG bytes. Pillow is imported lazily, so the bot runs without the `draw` extra."""

from __future__ import annotations

import importlib
import io
from dataclasses import dataclass
from typing import Any

from lamppost.views import WeeklyReport

MARGIN = 16
LABEL_WIDTH = 96
PLOT_WIDTH = 960
ROW_HEIGHT = 40
TICK_HEIGHT = 28
LEGEND_HEIGHT = 64
LEGEND_BAR_WIDTH = 240
MIN_BLOCK_WIDTH = 4
FONT_SIZE = 14
ROWS = 7
HOUR_TICKS = (0, 6, 12, 18, 24)
SLOTS_PER_HOUR = 4

# Nine viridis stops (colour-blind safe), from the lowest to the highest value.
VIRIDIS = (
    (68, 1, 84),
    (72, 39, 120),
    (62, 73, 137),
    (49, 104, 142),
    (38, 130, 142),
    (31, 158, 137),
    (53, 183, 121),
    (109, 205, 89),
    (253, 231, 37),
)
GREY = (217, 217, 217)
BACKGROUND = (255, 255, 255)
INK = (51, 51, 51)


class DrawUnavailable(Exception):
    """Pillow is not installed (the `draw` extra)."""


@dataclass(frozen=True)
class HeatmapLabels:
    weekdays: tuple[str, str, str, str, str, str, str]
    no_data: str
    legend: str  # e.g. "average players"


def available() -> bool:
    """True when Pillow imports. Checked on each call, never cached, so a missing Pillow is seen as it is."""
    try:
        importlib.import_module("PIL")
    except ImportError:
        return False
    return True


def _pillow() -> tuple[Any, Any, Any]:
    if not available():
        raise DrawUnavailable("Pillow is not installed")
    from PIL import Image, ImageDraw, ImageFont  # lazy by design, see available()

    return Image, ImageDraw, ImageFont


def _ramp(t: float) -> tuple[int, int, int]:
    """The viridis colour at fraction t (0 to 1), interpolated between the stops."""
    scaled = min(max(t, 0.0), 1.0) * (len(VIRIDIS) - 1)
    low = int(scaled)
    high = min(low + 1, len(VIRIDIS) - 1)
    frac = scaled - low
    a, b = VIRIDIS[low], VIRIDIS[high]
    return (round(a[0] + (b[0] - a[0]) * frac), round(a[1] + (b[1] - a[1]) * frac), round(a[2] + (b[2] - a[2]) * frac))


def _cell_colour(value: float | None, top: float, insufficient: bool) -> tuple[int, int, int]:
    if insufficient or value is None:
        return GREY
    return _ramp(value / top if top > 0 else 0.0)


def _column_edges(report: WeeklyReport, plot_left: int) -> list[int]:
    """Left edge of each block, then the right edge of the last one. Widths follow each block's slot count."""
    total = sum(block.end_slot - block.start_slot for block in report.blocks)
    edges = [plot_left]
    spent = 0
    for block in report.blocks:
        spent += block.end_slot - block.start_slot
        edges.append(plot_left + round(PLOT_WIDTH * spent / total) if total else plot_left)
    return edges


def render_heatmap(report: WeeklyReport, labels: HeatmapLabels) -> bytes:
    Image, ImageDraw, ImageFont = _pillow()
    font = ImageFont.load_default(size=FONT_SIZE)
    plot_left = MARGIN + LABEL_WIDTH
    grid_bottom = MARGIN + ROWS * ROW_HEIGHT
    legend_top = grid_bottom + TICK_HEIGHT
    width = LABEL_WIDTH + PLOT_WIDTH + 2 * MARGIN
    height = legend_top + LEGEND_HEIGHT + MARGIN
    img = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(img)

    insufficient = report.insufficient_data
    values = [v for row in report.cells for v in row if v is not None]
    top = max(values) if values else 0.0
    edges = _column_edges(report, plot_left)

    for row, cells in enumerate(report.cells):
        y0 = MARGIN + row * ROW_HEIGHT
        draw.text((plot_left - 8, y0 + ROW_HEIGHT // 2), labels.weekdays[row], fill=INK, font=font, anchor="rm")
        for index, value in enumerate(cells):
            x0, x1 = edges[index], max(edges[index + 1], edges[index] + MIN_BLOCK_WIDTH)
            colour = _cell_colour(value, top, insufficient)
            draw.rectangle((x0, y0, x1 - 1, y0 + ROW_HEIGHT - 1), fill=colour)

    if insufficient:
        draw.text((plot_left + PLOT_WIDTH // 2, (MARGIN + grid_bottom) // 2), labels.no_data,
                  fill=INK, font=font, anchor="mm")

    for hour in HOUR_TICKS:
        x = _tick_x(report, edges, hour, plot_left + PLOT_WIDTH)
        draw.line((x, grid_bottom, x, grid_bottom + 4), fill=INK)
        draw.text((x, grid_bottom + 6), f"{hour:02d}", fill=INK, font=font, anchor="ma")

    bar_top = legend_top + 12
    for offset in range(LEGEND_BAR_WIDTH):
        colour = _ramp(offset / (LEGEND_BAR_WIDTH - 1))
        draw.line((plot_left + offset, bar_top, plot_left + offset, bar_top + 14), fill=colour)
    draw.text((plot_left, bar_top + 20), f"{0:g}", fill=INK, font=font, anchor="lt")
    draw.text((plot_left + LEGEND_BAR_WIDTH, bar_top + 20), f"{top:g}", fill=INK, font=font, anchor="rt")
    draw.text((plot_left + LEGEND_BAR_WIDTH + 16, bar_top + 7), labels.legend, fill=INK, font=font, anchor="lm")

    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def _tick_x(report: WeeklyReport, edges: list[int], hour: int, plot_right: int) -> int:
    """x of an hour tick: the left edge of the first block starting at or after that hour, else the plot's right edge."""
    for index, block in enumerate(report.blocks):
        if block.start_slot >= hour * SLOTS_PER_HOUR:
            return edges[index]
    return plot_right
