# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""lamppost_draw.heatmap: the weekly heatmap PNG. Pillow is the optional `draw` extra; this file decodes the PNG with it."""

import io
import sys

import pytest
from PIL import Image

from lamppost.stats.template import Block
from lamppost.views import WeeklyReport
from lamppost_draw import heatmap
from lamppost_draw.heatmap import DrawUnavailable, HeatmapLabels, available, render_heatmap

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
LABELS = HeatmapLabels(
    weekdays=("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    no_data="No data yet",
    legend="average players",
)
OTHER_LABELS = HeatmapLabels(
    weekdays=("Ma", "Di", "Mi", "Do", "Fr", "Sa", "So"),
    no_data="Noch keine Daten",
    legend="mittlere Spieler",
)
# The first and last stops of the hard-coded viridis palette, and the grey of an empty cell.
VIRIDIS_LOW = (68, 1, 84)
VIRIDIS_HIGH = (253, 231, 37)
GREY = (217, 217, 217)
# Two blocks: an 8-slot block (2 hours) then a 1-slot block (15 minutes).
DEFAULT_BLOCKS = (Block(0, 8), Block(8, 9))
PLOT_LEFT = heatmap.MARGIN + heatmap.LABEL_WIDTH


def _report(cells, blocks=DEFAULT_BLOCKS, *, insufficient=False):
    return WeeklyReport(
        server_id=1001,
        title="Server",
        week_start="2026-11-23",
        blocks=tuple(blocks),
        cells=tuple(tuple(row) for row in cells),
        busiest=None,
        peak=None,
        hours_played=0.0,
        insufficient_data=insufficient,
    )


def _image(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def _row_y(row: int) -> int:
    return heatmap.MARGIN + row * heatmap.ROW_HEIGHT + heatmap.ROW_HEIGHT // 2


def _runs(img: Image.Image, y: int, x0: int, x1: int) -> list[tuple[tuple[int, int, int], int]]:
    runs: list[tuple[tuple[int, int, int], int]] = []
    for x in range(x0, x1):
        colour = img.getpixel((x, y))
        if runs and runs[-1][0] == colour:
            runs[-1] = (colour, runs[-1][1] + 1)
        else:
            runs.append((colour, 1))
    return runs


def test_render_returns_a_png_of_the_expected_width():
    png = render_heatmap(_report([[1.0, 0.0]] * 7), LABELS)
    assert png.startswith(PNG_SIGNATURE)
    img = _image(png)
    assert img.width == heatmap.LABEL_WIDTH + heatmap.PLOT_WIDTH + 2 * heatmap.MARGIN


def test_seven_rows_run_monday_at_the_top_as_seven_bands():
    cells = [[row / 6, row / 6] for row in range(7)]
    img = _image(render_heatmap(_report(cells), LABELS))
    sampled = [img.getpixel((PLOT_LEFT + 10, _row_y(row))) for row in range(7)]
    assert len(set(sampled)) == 7
    assert sampled[0] == VIRIDIS_LOW  # Monday, the first row, holds the lowest value
    assert sampled[6] == VIRIDIS_HIGH  # Sunday, the last row, holds the maximum


def test_a_two_hour_block_is_proportionally_wider_than_a_fifteen_minute_block():
    img = _image(render_heatmap(_report([[1.0, 0.0]] * 7), LABELS))
    runs = _runs(img, _row_y(0), PLOT_LEFT, PLOT_LEFT + heatmap.PLOT_WIDTH)
    assert [colour for colour, _ in runs] == [VIRIDIS_HIGH, VIRIDIS_LOW]
    wide, narrow = runs[0][1], runs[1][1]
    assert abs(wide - heatmap.PLOT_WIDTH * 8 / 9) <= 1
    assert abs(narrow - heatmap.PLOT_WIDTH * 1 / 9) <= 1
    assert wide + narrow == heatmap.PLOT_WIDTH


def test_a_none_cell_is_grey_and_a_filled_cell_is_not():
    img = _image(render_heatmap(_report([[None, 1.0]] * 7), LABELS))
    assert img.getpixel((PLOT_LEFT + 10, _row_y(0))) == GREY
    assert img.getpixel((PLOT_LEFT + heatmap.PLOT_WIDTH - 10, _row_y(0))) == VIRIDIS_HIGH


def test_insufficient_data_draws_every_cell_grey():
    cells = [[1.0, 0.0]] * 7
    flagged = render_heatmap(_report(cells, insufficient=True), LABELS)
    plain = render_heatmap(_report(cells, insufficient=False), LABELS)
    img = _image(flagged)
    assert img.getpixel((PLOT_LEFT + 10, _row_y(0))) == GREY
    assert img.getpixel((PLOT_LEFT + heatmap.PLOT_WIDTH - 10, _row_y(6))) == GREY
    assert _image(plain).getpixel((PLOT_LEFT + 10, _row_y(0))) == VIRIDIS_HIGH
    assert flagged != plain


def test_labels_are_drawn_into_the_image():
    cells = [[1.0, 0.0]] * 7
    assert render_heatmap(_report(cells), LABELS) != render_heatmap(_report(cells), OTHER_LABELS)
    flagged = _report(cells, insufficient=True)
    assert render_heatmap(flagged, LABELS) != render_heatmap(flagged, OTHER_LABELS)


def test_the_same_report_renders_the_same_bytes():
    report = _report([[0.5, None]] * 7)
    assert render_heatmap(report, LABELS) == render_heatmap(report, LABELS)


def test_available_is_true_with_pillow_installed():
    assert available() is True


def test_without_pillow_available_is_false_and_render_raises(monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)
    assert available() is False
    with pytest.raises(DrawUnavailable):
        render_heatmap(_report([[1.0, 0.0]] * 7), LABELS)
    monkeypatch.undo()
    # The check is not cached: once Pillow is importable again, it is reported available again.
    assert available() is True
