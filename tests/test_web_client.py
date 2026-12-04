# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's client: the committed reblock fixture must match the core, and the Node tests for the pure modules
must pass. The Node run is skipped when node is not on PATH."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from lamppost.stats.report import GridCell, cell_values
from lamppost.stats.template import format_template, parse_template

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


def test_the_fixture_canonical_form_is_the_core_canonical_form() -> None:
    for case in _load_cases():
        assert case["canonical"] == format_template(parse_template(case["template"])), case["template"]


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


STATIC = PROJECT / "src" / "lamppost_web" / "static"
PAGE_SOURCES = sorted(
    path for path in STATIC.rglob("*")
    if path.is_file() and "vendor" not in path.parts and "test" not in path.parts and path.suffix in {".mjs", ".css", ".html"}
)
IMPORT_SPECIFIER = re.compile(r"""(?:import|export)\b[^'";]*?\bfrom\s+['"]([^'"]+)['"]|\bimport\s+['"]([^'"]+)['"]""")
DOM_ESCAPES = re.compile(
    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|"
    r"setAttribute\(\s*['\"]style|\bstyle\s*=\s*[\"']"
)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.controls: list[dict[str, str | None]] = []
        self.inline: list[str] = []
        self.styled: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in {"input", "select", "button", "textarea"}:
            self.controls.append(attributes)
        if tag == "style" or (tag == "script" and "src" not in attributes):
            self.inline.append(tag)
        if "style" in attributes:
            self.styled.append(tag)


def _page() -> _Page:
    page = _Page()
    page.feed((STATIC / "index.html").read_text(encoding="utf-8"))
    return page


def test_index_has_no_inline_script_or_style_and_links_only_its_own_assets() -> None:
    page = _page()
    assert page.inline == []
    assert page.styled == []
    text = (STATIC / "index.html").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/static/app.css">' in text
    assert '<script type="module" src="/static/app.mjs"></script>' in text


def test_every_control_on_the_page_carries_a_testid() -> None:
    controls = _page().controls
    assert len(controls) >= 15
    assert [control for control in controls if not control.get("data-testid")] == []


def test_the_client_never_writes_styles_or_markup_through_the_dom() -> None:
    offenders = [path.name for path in PAGE_SOURCES if DOM_ESCAPES.search(path.read_text(encoding="utf-8"))]
    assert offenders == []


def test_every_module_import_resolves_to_a_shipped_file() -> None:
    problems: list[str] = []
    for path in PAGE_SOURCES:
        if path.suffix != ".mjs":
            continue
        for first, second in IMPORT_SPECIFIER.findall(path.read_text(encoding="utf-8")):
            specifier = first or second
            if specifier.startswith("/static/"):
                target = STATIC / specifier[len("/static/"):]
            elif specifier.startswith("./") or specifier.startswith("../"):
                target = (path.parent / specifier).resolve()
            else:
                problems.append(f"{path.name}: bare specifier")
                continue
            if not target.is_file():
                problems.append(f"{path.name}: missing {target.name}")
    assert problems == []


def test_echarts_uses_the_canvas_renderer_and_rich_text_tooltips() -> None:
    for name in ("timeseries.mjs", "heatmap.mjs"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "renderer: 'canvas'" in text, name
        assert "renderMode: 'richText'" in text, name


def test_the_page_publishes_its_state_on_the_body() -> None:
    text = (STATIC / "app.mjs").read_text(encoding="utf-8")
    assert "document.body.dataset.state = JSON.stringify(" in text


def test_the_page_sources_are_ascii() -> None:
    for path in PAGE_SOURCES:
        path.read_text(encoding="utf-8").encode("ascii")
