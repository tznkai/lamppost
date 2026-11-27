# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Upgrade compatibility: a v0.5.0 deployment's data paths and database keep working under the LampPost names.

Process tests reuse `child_env`, `run_panel` and `json_lines` from tests/test_main.py. The database is built by
`seed_v10`, which runs the real migrations up to schema 10.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import sqlite3
import sys
from pathlib import Path

import pytest

import lamppost.store.db as dbmod
from lamppost_fluxer.config import Config
from lamppost.store.db import LATEST_VERSION
from tests.fakes import FakeFluxerState, expect, hold, make_gateway_app, make_rest_app, send, wait_until
from tests.test_main import (
    BOUND,
    GAMES_CHANNEL,
    TOKEN,
    child_env,
    run_panel,
    wait_for_ok_status,
)
from tests.v10_fixture import (
    BOTH_CHANNEL,
    COPY_CHANNEL,
    DM_CHANNEL,
    LOCAL_CHANNEL,
    PLAY_NOW_CHANNEL,
    V10Rows,
    seed_v10,
)

def _seeded_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, V10Rows]:
    data = tmp_path / "data"
    data.mkdir()
    rows = seed_v10(data / "panel.db", monkeypatch)
    return data, rows


def _card_row(db: Path) -> tuple:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT c.id, c.slug, b.message_id FROM cards c "
                            "JOIN fluxer_card_message b ON b.card_id = c.id WHERE c.id = 1").fetchone()


def _card_patched(state: FakeFluxerState, message_id: str) -> bool:
    return any(r.method == "PATCH" and r.path == f"/api/v1/channels/{GAMES_CHANNEL}/messages/{message_id}"
               for r in state.requests)


def test_seed_v10_leaves_the_callers_monkeypatch_alone(tmp_path, monkeypatch):
    # A patch the caller set before the helper runs must survive it. The value is one the real code never holds.
    caller_value = 42
    monkeypatch.setattr(dbmod, "LATEST_VERSION", caller_value)
    data = tmp_path / "data"
    data.mkdir()
    seed_v10(data / "panel.db", monkeypatch)
    assert dbmod.LATEST_VERSION == caller_value


# AC1.1: the same database and status paths under the new package name ----------------------------------

async def test_purge_keeps_the_v10_database_and_writes_the_status_file(tmp_path, monkeypatch):
    data, rows = _seeded_dir(tmp_path, monkeypatch)
    env = child_env(tmp_path, DATA_DIR=str(data))  # no DB_PATH or PURGE_STATUS_PATH: the defaults

    code, out, err = await run_panel(env, tmp_path, "purge")

    assert code == 0, err
    assert "Traceback" not in err
    assert (data / "purge-status.json").is_file()
    assert json.loads((data / "purge-status.json").read_bytes())["ok"] is True
    assert _card_row(data / "panel.db") == (rows.card_id, "alpha", rows.card_message_id)
    assert sorted(p.name for p in data.glob("*.db")) == ["panel.db"]


async def test_run_against_the_v10_database_edits_the_seeded_card_message(aiohttp_server, tmp_path, monkeypatch):
    data, rows = _seeded_dir(tmp_path, monkeypatch)

    async def gateway_script(ws, index, state):
        await send(ws, 10, {"heartbeat_interval": 30000})
        await expect(ws, 2)
        await send(ws, 0, {"session_id": "S1", "user": {"id": "5000"}}, t="READY", s=1)
        await hold(ws)

    gateway_server = await aiohttp_server(make_gateway_app(gateway_script))
    gateway_url = str(gateway_server.make_url("/gateway").with_scheme("ws"))
    state = FakeFluxerState(gateway_url=gateway_url)
    # The seeded messages exist on the fake, so the first tick edits them and posts nothing.
    for channel, message in (
        (GAMES_CHANNEL, rows.card_message_id), (GAMES_CHANNEL, rows.board_message_id),
        (COPY_CHANNEL, rows.copy_message_id), (LOCAL_CHANNEL, rows.session_message_id),
        (LOCAL_CHANNEL, rows.poll_message_id), (DM_CHANNEL, rows.ballot_message_id),
        (BOTH_CHANNEL, rows.mirror_message_id), (PLAY_NOW_CHANNEL, rows.play_now_message_id),
        (DM_CHANNEL, rows.wake_message_id),
    ):
        state.messages[(channel, message)] = {"content": "seeded"}
    rest = await aiohttp_server(make_rest_app(state))
    env = child_env(tmp_path, DATA_DIR=str(data), FLUXER_INSTANCE_URL=None,
                    FLUXER_API_URL=str(rest.make_url("/api")).rstrip("/"),
                    FLUXER_GATEWAY_URL=gateway_url, GAMES_CHANNEL_ID=GAMES_CHANNEL)

    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "lamppost_fluxer", "run", env=env, cwd=str(tmp_path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    seen: list[str] = []
    started: set[str] = set()
    try:
        assert proc.stdout is not None
        while not {"ready", "poller_started"} <= started:
            line = await asyncio.wait_for(proc.stdout.readline(), BOUND)
            if not line:
                raise AssertionError(f"exited before ready: {seen}")
            seen.append(line.decode())
            started.add(json.loads(seen[-1]).get("event"))
        await asyncio.wait_for(wait_for_ok_status(data / "purge-status.json"), BOUND)
        # The first tick edits the seeded card message after startup. Stop only once that PATCH has been answered,
        # so the signal cannot land before the request is sent.
        await wait_until(lambda: _card_patched(state, rows.card_message_id), timeout=10.0,
                         waiting_for="the seeded card edit")
        proc.send_signal(signal.SIGTERM)
        out_bytes, err_bytes = await asyncio.wait_for(proc.communicate(), BOUND)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()

    out = "".join(seen) + out_bytes.decode()
    assert proc.returncode == 0, err_bytes.decode()
    assert "Traceback" not in err_bytes.decode()
    assert TOKEN not in out
    assert _card_row(data / "panel.db") == (rows.card_id, "alpha", rows.card_message_id)
    # The same database was used: the seeded card message was edited in place and no new card was posted.
    card_patches = [r for r in state.requests if r.method == "PATCH"
                    and r.path == f"/api/v1/channels/{GAMES_CHANNEL}/messages/{rows.card_message_id}"]
    assert card_patches
    assert not [r for r in state.requests if r.method == "POST"
                and r.path == f"/api/v1/channels/{GAMES_CHANNEL}/messages"]


# AC1.3: a changed default never creates a new empty database --------------------------------------------

async def test_purge_with_an_empty_data_dir_creates_only_panel_db(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    env = child_env(tmp_path, DATA_DIR=str(data))

    code, _out, err = await run_panel(env, tmp_path, "purge")

    assert code == 0, err
    assert sorted(p.name for p in data.glob("*.db")) == ["panel.db"]
    with contextlib.closing(sqlite3.connect(data / "panel.db")) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION


def test_default_paths_stay_under_data_dir_with_the_v0_5_0_names():
    env = {"FLUXER_TOKEN": TOKEN, "SESSION_TIME_ZONE": "UTC",
           "FLUXER_INSTANCE_URL": "https://fluxer.invalid", "ADMIN_USER_IDS": "1001", "DATA_DIR": "x"}
    config = Config.from_env(env)

    assert config.db_path == Path("x/panel.db")
    assert config.purge_status_path == Path("x/purge-status.json")
