# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hand-run browser smoke check of the web applet under its strict CSP.

It seeds a temporary data directory through the core (three synthetic servers of two game kinds, 15 days of samples),
starts `python -m lamppost_web` on a free localhost port, and drives headless Chromium through the explorer page:
the load, the filters, the slider zoom, the brush, the heatmap cell, the hash restore and the copy-template button.
Each check prints its own PASS or FAIL line. The page must produce no console error, no page error and no CSP report.

It needs no Fluxer .env, so it does not use _live.live(). It is never run by CI.

Run from the project root, once:
    uv pip install --python .venv/bin/python -e '.[smoke]' && .venv/bin/playwright install chromium
then:
    .venv/bin/python tools/live/web_smoke.py

Exit codes: 0 every check passed; 1 any check failed or the run errored; 2 refused (Playwright or Chromium is missing).
Output never carries a host beyond 127.0.0.1, and no id beyond the synthetic seeded ones.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any

from lamppost.app import open_database
from lamppost.domain import cards
from lamppost.stats.sweep import sweep
from lamppost.stats.template import Block, format_template, parse_template

DAY = 86400
UTC_ZONE = "UTC"
UTC = ZoneInfo(UTC_ZONE)
HOST = "127.0.0.1"
PROBE_IP = ".".join(["203", "0", "113", "77"])   # built from parts, as tests/test_web_api.py does
ADDRESS = "play.example.invalid"
PORT = 27015
CACHE_DIR = Path(os.path.expanduser("~")) / ".cache"
SERVER_READY_SECONDS = 30
MAX_SECRET_RUN = re.compile(r"\d{5,}")

_redacted: list[str] = []   # the exact strings to hide from every printed line


def out(text: str) -> None:
    """The only print path. Every line passes through redact()."""
    print(redact(text), flush=True)


def redact(text: str) -> str:
    for secret in _redacted:
        text = text.replace(secret, "<redacted>")
    return MAX_SECRET_RUN.sub("<n>", text)


class CheckFailed(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


async def seed(path: Path, now: int) -> dict[str, int]:
    """Three cards: two minecraft-like and a2s-like kinds. Alpha has 15 days of five-minute samples, beta the same with
    fewer players, and gamma one day only (a sparse grid). The probe hosts are never printed."""
    db = open_database(path)
    ids: dict[str, int] = {}
    created = now - 16 * DAY

    def create(conn: Any) -> None:
        for slug, title, kind, host in (
            ("alpha", "Smoke Alpha Title", "minecraft", PROBE_IP),
            ("beta", "Smoke Beta Venue", "a2s", ADDRESS),
            ("gamma", "Smoke Gamma Sparse", "a2s", ADDRESS),
        ):
            card_id = cards.create_card(conn, slug=slug, title=title, author_id="1000", now=created)
            cards.set_state(conn, card_id, "live", created)
            cards.set_probe(conn, card_id, cards.ProbeRef(kind, host, PORT))
            ids[slug] = card_id

    await db.run(create)
    start = (now // 300) * 300 - 15 * DAY
    rows: list[tuple[int, int, str, int, int]] = []
    for ts in range(start, now - 60, 300):
        rows.append((ids["alpha"], ts, "up", 3 + (ts // 300) % 5, 20))
        rows.append((ids["beta"], ts, "up", 1 + (ts // 300) % 4, 16))
    for ts in range(start, start + DAY, 300):
        rows.append((ids["gamma"], ts, "up", 2, 10))
    await db.run(lambda c: c.executemany(
        "INSERT INTO stat_sample (server_id, ts, state, online, max) VALUES (?, ?, ?, ?, ?)", rows))
    await db.run(lambda c: sweep(c, now=now, carry=180, tz=UTC))
    db.close()
    return ids


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def start_server(data_dir: Path, db_path: Path, port: int) -> subprocess.Popen[bytes]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "DATA_DIR": str(data_dir), "DB_PATH": str(db_path), "SESSION_TIME_ZONE": UTC_ZONE,
        "WEB_BIND": HOST, "WEB_PORT": str(port), "LOG_LEVEL": "WARNING",
    }
    return subprocess.Popen([sys.executable, "-m", "lamppost_web"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_for_config(base: str, proc: subprocess.Popen[bytes]) -> dict[str, Any]:
    deadline = time.monotonic() + SERVER_READY_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise CheckFailed(f"the web process exited with {proc.returncode} before it answered")
        try:
            with urllib.request.urlopen(f"{base}/api/config", timeout=2) as reply:
                return json.loads(reply.read())
        except OSError:
            time.sleep(0.2)
    raise CheckFailed("the web process did not answer /api/config")


def stop_server(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=15)


class Recorder:
    """Every console error or warning and every page error, from every page of the one context."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def watch(self, page: Any) -> None:
        page.on("console", self._console)
        page.on("pageerror", self._page_error)

    def _console(self, message: Any) -> None:
        if message.type in ("error", "warning"):
            self.messages.append((message.type, message.text))

    def _page_error(self, error: Any) -> None:
        self.messages.append(("pageerror", str(error)))


def hash_params(page: Any) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(str(page.evaluate("location.hash")).lstrip("#"), keep_blank_values=True))


def page_state(page: Any) -> dict[str, Any]:
    return json.loads(page.locator("body").get_attribute("data-state") or "{}")


def wait_for_state(page: Any, predicate_js: str) -> None:
    page.wait_for_function(f"() => {{ const s = document.body.dataset.state; "
                           f"if (!s) return false; const state = JSON.parse(s); return ({predicate_js}); }}",
                           timeout=10000)


def wait_for_range_change(page: Any, before: Any) -> None:
    wait_for_state(page, f"JSON.stringify(state.range) !== {json.dumps(json.dumps(before))}")


# The chart's pixels are copied to an offscreen canvas first, so reading them never touches the chart's own context.
PIXELS_JS = """(testid) => {
    const root = document.querySelector(`[data-testid="${testid}"]`);
    return [...root.querySelectorAll('canvas')].map((canvas) => {
        const copy = document.createElement('canvas');
        copy.width = canvas.width;
        copy.height = canvas.height;
        const context = copy.getContext('2d', { willReadFrequently: true });
        context.drawImage(canvas, 0, 0);
        return context.getImageData(0, 0, copy.width, copy.height).data;
    });
}"""


def canvas_has_pixels(page: Any, testid: str) -> bool:
    return bool(page.evaluate(f"""(testid) => {{
        const layers = ({PIXELS_JS})(testid);
        return layers.some((data) => data.some((value, index) => index % 4 === 3 && value !== 0));
    }}""", testid))


def canvas_fingerprint(page: Any, testid: str) -> int:
    return int(page.evaluate(f"""(testid) => {{
        let hash = 0;
        for (const data of ({PIXELS_JS})(testid)) {{
            for (let i = 0; i < data.length; i += 4) hash = (hash * 31 + data[i] + data[i + 1] * 7) | 0;
        }}
        return hash;
    }}""", testid))


def drag(page: Any, start: tuple[float, float], end: tuple[float, float]) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=12)
    page.mouse.up()


def heatmap_cell_point(page: Any, weekday: int, slot: int) -> tuple[float, float]:
    box = page.get_by_test_id("heatmap-chart").bounding_box()
    require(box is not None, "the heatmap has no box")
    plot_w = box["width"] - 52 - 16
    plot_h = box["height"] - 16 - 72
    x = box["x"] + 52 + (slot + 0.5) / 96 * plot_w
    y = box["y"] + 16 + (weekday + 0.5) / 7 * plot_h
    return x, y


def run_browser(base: str, ids: dict[str, int], config: dict[str, Any]) -> tuple[Checks, Recorder]:
    from playwright.sync_api import sync_playwright

    checks = Checks()
    recorder = Recorder()
    expected_block = next(i for i, block in enumerate(parse_template(config["blocks"]))
                          if _holds(block, 20))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            # Tall enough that the whole page is in view, so every mouse position is on screen.
            context = browser.new_context(permissions=["clipboard-read", "clipboard-write"],
                                          viewport={"width": 1280, "height": 1300})
            try:
                context.add_init_script(
                    "document.addEventListener('securitypolicyviolation', (e) => "
                    "console.error('csp:' + e.violatedDirective));")
                page = context.new_page()
                recorder.watch(page)
                steps = Steps(page, ids, expected_block, base, context, recorder)
                steps.run(checks)
            finally:
                context.close()
        finally:
            browser.close()
    return checks, recorder


def _holds(block: Block, slot: int) -> bool:
    return block.start_slot <= slot < block.end_slot


class Checks:
    def __init__(self) -> None:
        self.failed = 0
        self.passed = 0

    def check(self, name: str, action: Callable[[], None]) -> None:
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - every check reports on its own line; the type and message only
            self.failed += 1
            detail = str(exc).splitlines()[0] if str(exc) else ""
            out(f"FAIL {name}: {type(exc).__name__}: {detail[:300]}")
        else:
            self.passed += 1
            out(f"PASS {name}")


class Steps:
    def __init__(self, page: Any, ids: dict[str, int], expected_block: int, base: str, context: Any,
                 recorder: Recorder) -> None:
        self.page = page
        self.ids = ids
        self.expected_block = expected_block
        self.base = base
        self.context = context
        self.recorder = recorder

    def run(self, checks: Checks) -> None:
        page = self.page
        page.goto(self.base + "/")
        wait_for_state(page, "true")
        page.wait_for_function("() => document.querySelector('[data-testid=status]').textContent !== 'Loading.'",
                               timeout=15000)
        checks.check("AC6.7 the page loads and both charts draw", self.load_draws)
        checks.check("AC6.7 no console error, page error or CSP report so far", self.no_errors_so_far)
        checks.check("AC6.6 choosing a game kind narrows the server list", self.kind_filter)
        checks.check("AC6.6 choosing a server sends its id to the buckets request", self.server_filter)
        checks.check("AC6.6 slider zoom changes the hash's zoom range", self.slider_zoom)
        checks.check("AC6.6 brush changes the hash's range and the two-week heatmap", self.brush)
        checks.check("AC6.6 cross-filtering: a heatmap cell sets the hash, a second click clears it", self.cell_click)
        checks.check("AC6.8 a new page with the saved hash shows the same selections", self.hash_restore)
        checks.check("AC6.8 copy template gives the template the page shows, and it parses", self.copy_template)
        checks.check("AC6.7 no console error, page error or CSP report at the end", self.no_errors_at_end)

    def load_draws(self) -> None:
        require(canvas_has_pixels(self.page, "timeseries-chart"), "the time-series canvas is blank")
        require(canvas_has_pixels(self.page, "heatmap-chart"), "the heatmap canvas is blank")

    def no_errors_so_far(self) -> None:
        self.assert_no_errors()

    def assert_no_errors(self) -> None:
        bad = [text for kind, text in self.recorder.messages]
        require(not bad, f"{len(bad)} console or page error or warning message(s) recorded")
        csp = [text for _, text in self.recorder.messages if "csp:" in text or "unsafe-eval" in text
               or "Content Security Policy" in text]
        require(not csp, "a CSP or eval report was recorded")

    def kind_filter(self) -> None:
        page = self.page
        options = page.get_by_test_id("server-filter").locator("option")
        page.get_by_test_id("kind-filter").select_option("minecraft")
        require(options.count() == 1, f"expected one minecraft server, saw {options.count()}")
        require(hash_params(page).get("k") == "minecraft", "the hash does not hold the kind")
        page.get_by_test_id("kind-filter").select_option("")
        require(options.count() == 3, f"expected three servers with any kind, saw {options.count()}")

    def server_filter(self) -> None:
        page = self.page
        alpha = str(self.ids["alpha"])
        page.wait_for_timeout(1100)   # the buckets cache is keyed by the second, so the next draw must ask again
        with page.expect_request(lambda r: "/api/buckets" in r.url and f"server={alpha}" in r.url,
                                 timeout=5000):
            page.get_by_test_id("server-filter").select_option(alpha)
        require(hash_params(page).get("s") == alpha, "the hash does not hold the chosen server")

    def slider_zoom(self) -> None:
        page = self.page
        before = page_state(page).get("range")
        box = page.get_by_test_id("timeseries-chart").bounding_box()
        require(box is not None, "the time-series chart has no box")
        left = (box["x"] + 138, box["y"] + box["height"] - 30)   # the slider's left handle at full range
        drag(page, left, (box["x"] + box["width"] * 0.35, left[1]))
        wait_for_range_change(page, before)
        require(hash_params(page).get("r", "") != "", "the zoom did not reach the hash")

    def brush(self) -> None:
        page = self.page
        page.get_by_test_id("source").select_option("buckets")
        wait_for_state(page, 'state.source === "buckets"')
        page.wait_for_timeout(500)
        before = canvas_fingerprint(page, "heatmap-chart")
        range_before = page_state(page).get("range")
        box = page.get_by_test_id("timeseries-chart").bounding_box()
        require(box is not None, "the time-series chart has no box")
        brush_icon = (box["x"] + box["width"] - 85, box["y"] + 25)   # the lineX toolbox icon, top right
        page.mouse.click(*brush_icon)
        drag(page, (box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.4),
             (box["x"] + box["width"] * 0.6, box["y"] + box["height"] * 0.4))
        wait_for_range_change(page, range_before)
        page.wait_for_timeout(500)
        require(canvas_fingerprint(page, "heatmap-chart") != before, "the heatmap did not change after the brush")
        page.get_by_test_id("source").select_option("grid")
        wait_for_state(page, 'state.source === "grid"')

    def cell_click(self) -> None:
        page = self.page
        page.wait_for_timeout(300)
        x, y = heatmap_cell_point(page, weekday=0, slot=20)
        page.mouse.click(x, y)
        wait_for_state(page, f'state.cell && state.cell.weekday === 0 && state.cell.block === {self.expected_block}')
        require(hash_params(page).get("c") == f"0-{self.expected_block}", "the hash does not hold the cell")
        page.mouse.click(x, y)
        wait_for_state(page, "state.cell === null")
        require(hash_params(page).get("c", "") == "", "the cell did not clear")

    def hash_restore(self) -> None:
        page = self.page
        page.get_by_test_id("source").select_option("grid")
        wait_for_state(page, 'state.source === "grid"')
        expected = page_state(page)
        expected_servers = [str(value) for value in expected["servers"]]
        other = self.context.new_page()
        self.recorder.watch(other)
        try:
            other.goto(page.url)
            wait_for_state(other, "true")
            restored = page_state(other)
            require(restored == expected, "the restored page state differs from the saved state")
            selected = other.get_by_test_id("server-filter").evaluate(
                "(select) => [...select.selectedOptions].map((option) => option.value)")
            require(selected == expected_servers, "the server filter does not show the saved selection")
            require(other.get_by_test_id("kind-filter").input_value() == expected["kind"],
                    "the kind filter does not show the saved kind")
            require(other.get_by_test_id("source").input_value() == expected["source"],
                    "the source does not show the saved source")
        finally:
            other.close()

    def copy_template(self) -> None:
        page = self.page
        handle = page.get_by_test_id("boundary-0")
        handle_box = handle.bounding_box()
        require(handle_box is not None, "the first boundary handle has no box")
        start = (handle_box["x"] + handle_box["width"] / 2, handle_box["y"] + handle_box["height"] / 2)
        track = page.get_by_test_id("boundary-track")
        track_box = track.bounding_box()
        require(track_box is not None, "the boundary track has no box")
        drag(page, start, (start[0] + track_box["width"] * 0.03, start[1]))
        wait_for_state(page, 'state.template !== ""')
        page.get_by_test_id("copy-template").click()
        page.wait_for_timeout(300)
        clipboard = page.evaluate("navigator.clipboard.readText()")
        shown = parse_template(page_state(page)["template"])
        require(clipboard == format_template(shown), "the clipboard differs from the page's blocks")
        require(format_template(parse_template(clipboard)) == clipboard, "the clipboard template does not round-trip")

    def no_errors_at_end(self) -> None:
        self.assert_no_errors()


def main() -> int:
    try:
        import playwright  # noqa: F401
    except ImportError:
        out("REFUSED: Playwright is not installed; run uv pip install --python .venv/bin/python -e '.[smoke]'")
        return 2
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    data_dir = Path(tempfile.mkdtemp(prefix="lamppost-smoke-", dir=CACHE_DIR))
    proc: subprocess.Popen[bytes] | None = None
    try:
        db_path = data_dir / "panel.db"
        ids = asyncio.run(seed(db_path, int(time.time())))
        port = free_port()
        _redacted.append(str(port))
        base = urllib.parse.urlunsplit(("http", f"{HOST}:{port}", "", "", ""))
        proc = start_server(data_dir, db_path, port)
        config = wait_for_config(base, proc)
        try:
            checks, recorder = run_browser(base, ids, config)
        except Exception as exc:  # noqa: BLE001 - a browser or page that cannot run is a failed run, type only
            if "Executable doesn't exist" in str(exc):
                out("REFUSED: the Chromium build for this Playwright is missing; run "
                    ".venv/bin/playwright install chromium")
                return 2
            out(f"FAIL run: {type(exc).__name__}")
            return 1
        out(f"{checks.passed} passed, {checks.failed} failed")
        return 0 if checks.failed == 0 else 1
    except Exception as exc:  # noqa: BLE001 - setup failed (seeding, the server); the type and message only
        out(f"FAIL setup: {type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
        return 1
    finally:
        if proc is not None:
            stop_server(proc)
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
