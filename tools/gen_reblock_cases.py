# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Writes tests/fixtures/reblock_cases.json: seeded random grids, each with the core's block means (cell_values) as the
expected cells. Run from the project directory: .venv/bin/python tools/gen_reblock_cases.py

The seed is fixed, so the output is the same on every run. tests/test_web_client.py recomputes the cells with the core
and fails when the committed fixture drifts. Each case also stores "canonical", the core's format_template of its template, which the Node test checks the browser's
formatTemplate against. Cells are stored as [sum, n] pairs (or null), sums are rounded to two
places and expected means to nine, so no long digit run appears in the file and the browser's count-weighted mean is
within 1e-9 of the stored value."""

from __future__ import annotations

import json
import random
from pathlib import Path

from lamppost.stats.report import GridCell, cell_values
from lamppost.stats.template import SLOTS, format_template, parse_template

SEED = 20261203
ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "reblock_cases.json"
TEMPLATES = (
    "02:00,08:00,15:00-24:00/15m",         # the AC5.1 template, the default
    "",                                     # one block for the whole day
    "00:15-23:45/15m",                      # 96 one-slot blocks
    "00:00-24:00/60m",                      # a range from midnight to the end of the day
    "00:00-06:00/60m,12:00",                # a range from midnight, then a single boundary
    "06:00-09:00/60m",                      # a range that ends mid-day
    "18:00-24:00/30m",                      # a range that ends at 24:00
    "00:00-02:00/15m",                      # a short range from midnight
    "08:00,15:00,21:00",                    # singles only
    "00:30,06:00-08:00/30m,23:00-24:00/15m",
)
DENSITY = (0.9, 0.5, 0.5, 0.3, 0.3, 0.3, 0.3, 0.3, 0.3, 0.3)   # the share of slots with data, per case


def _grid(rng: random.Random, density: float) -> tuple[tuple[GridCell | None, ...], ...]:
    rows = []
    for _ in range(7):
        row: list[GridCell | None] = []
        for _ in range(SLOTS):
            if rng.random() < density:
                row.append(GridCell(sum=round(rng.uniform(0, 40), 2), n=rng.randint(1, 6)))
            else:
                row.append(None)
        rows.append(tuple(row))
    return tuple(rows)


def _case(template: str, grid: tuple[tuple[GridCell | None, ...], ...]) -> dict[str, object]:
    cells = cell_values(grid, parse_template(template))
    return {
        "template": template,
        "canonical": format_template(parse_template(template)),
        "slots": [[None if cell is None else [cell.sum, cell.n] for cell in row] for row in grid],
        "expected_cells": [[None if value is None else round(value, 9) for value in row] for row in cells],
    }


def build() -> list[dict[str, object]]:
    rng = random.Random(SEED)
    return [_case(template, _grid(rng, DENSITY[index])) for index, template in enumerate(TEMPLATES)]


def main() -> int:
    lines = [json.dumps(case, separators=(",", ":")) for case in build()]
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text("[\n" + ",\n".join(lines) + "\n]\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
