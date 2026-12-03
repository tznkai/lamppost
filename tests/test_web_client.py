# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's client: the committed reblock fixture must match the core, and the Node tests for the pure modules
must pass. The Node run is skipped when node is not on PATH."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lamppost.stats.report import GridCell, cell_values
from lamppost.stats.template import parse_template

PROJECT = Path(__file__).resolve().parents[1]
FIXTURE = PROJECT / "tests" / "fixtures" / "reblock_cases.json"
NODE_TESTS = "src/lamppost_web/static/test/"
NODE_TIMEOUT_SECONDS = 120


def _load_cases() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _grid(rows: list[list[list[float] | None]]) -> tuple[tuple[GridCell | None, ...], ...]:
    return tuple(tuple(None if cell is None else GridCell(sum=cell[0], n=cell[1]) for cell in row) for row in rows)


def test_reblock_fixture_matches_the_core() -> None:
    cases = _load_cases()
    assert len(cases) == 10
    for case in cases:
        recomputed = cell_values(_grid(case["slots"]), parse_template(case["template"]))
        expected = case["expected_cells"]
        assert len(recomputed) == len(expected) == 7, case["template"]
        for got_row, want_row in zip(recomputed, expected, strict=True):
            assert len(got_row) == len(want_row), case["template"]
            for got, want in zip(got_row, want_row, strict=True):
                if want is None:
                    assert got is None, case["template"]
                else:
                    assert got == pytest.approx(want, abs=1e-9), case["template"]


def test_the_fixture_covers_midnight_and_day_end_templates() -> None:
    templates = {case["template"] for case in _load_cases()}
    assert "00:00-24:00/60m" in templates
    assert "18:00-24:00/30m" in templates
    assert "" in templates


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
def test_node_client_tests_pass() -> None:
    result = subprocess.run(
        ["node", "--test", NODE_TESTS], cwd=PROJECT, timeout=NODE_TIMEOUT_SECONDS,
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
