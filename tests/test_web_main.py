# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`python -m lamppost_web` as a process: exit codes, the refusals, and the one log record a mismatch writes."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

from lamppost.app import open_database
from lamppost.store.db import LATEST_VERSION

BOUND = 30   # seconds: generous for a cold interpreter, still a hard stop


def child_env(tmp_path: Path, **overrides: str | None) -> dict[str, str]:
    """A minimal env built from scratch. A value of None removes the key."""
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "SESSION_TIME_ZONE": "UTC",
        "DATA_DIR": str(tmp_path / "data"),
    }
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def run_web(tmp_path: Path, **overrides: str | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "lamppost_web"], env=child_env(tmp_path, **overrides),
        capture_output=True, text=True, timeout=BOUND, cwd=tmp_path,
    )


def test_importing_the_package_prints_nothing_and_starts_nothing(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "import lamppost_web, lamppost_web.app, lamppost_web.__main__"],
        env=child_env(tmp_path), capture_output=True, text=True, timeout=BOUND, cwd=tmp_path,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_a_bad_port_exits_2_and_names_the_variable(tmp_path):
    result = run_web(tmp_path, WEB_PORT="abc")
    assert result.returncode == 2
    assert "WEB_PORT" in result.stderr


def test_a_bad_heatmap_template_exits_2_and_names_the_variable(tmp_path):
    result = run_web(tmp_path, STATS_HEATMAP_BLOCKS="02:10")
    assert result.returncode == 2
    assert "STATS_HEATMAP_BLOCKS" in result.stderr


def test_a_missing_database_exits_3_and_creates_no_file(tmp_path):
    result = run_web(tmp_path)
    assert result.returncode == 3
    events = [json.loads(line)["event"] for line in result.stdout.splitlines() if line.strip()]
    assert events == ["web_database_missing"]
    assert not (tmp_path / "data" / "panel.db").exists()
    assert not (tmp_path / "data").exists()


def test_a_port_already_in_use_exits_1_with_one_record_and_no_address(tmp_path):
    path = tmp_path / "data" / "panel.db"
    open_database(path).close()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        result = run_web(tmp_path, WEB_PORT=str(port))
    assert result.returncode == 1
    events = [json.loads(line)["event"] for line in result.stdout.splitlines() if line.strip()]
    assert events == ["web_bind_failed"]
    assert "127.0.0.1" not in result.stdout and "127.0.0.1" not in result.stderr


def test_a_core_schema_mismatch_exits_3_with_one_record_and_leaves_the_file_alone(tmp_path):
    import sqlite3

    path = tmp_path / "data" / "panel.db"
    open_database(path).close()
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("UPDATE schema_versions SET version = ? WHERE component = 'core'", (LATEST_VERSION - 1,))
    conn.close()
    before = path.read_bytes()

    result = run_web(tmp_path)

    assert result.returncode == 3
    records = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    mismatches = [r for r in records if r["event"] == "web_schema_mismatch"]
    assert len(mismatches) == 1
    assert mismatches[0]["code"] == LATEST_VERSION - 1
    assert path.read_bytes() == before


def test_a_file_that_is_not_a_database_exits_3_with_one_unavailable_record(tmp_path):
    path = tmp_path / "data" / "panel.db"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"this is not a sqlite database" * 64)
    before = path.read_bytes()

    result = run_web(tmp_path)

    assert result.returncode == 3
    events = [json.loads(line)["event"] for line in result.stdout.splitlines() if line.strip()]
    assert events == ["web_database_unavailable"]
    assert path.read_bytes() == before


def test_a_command_line_argument_exits_2(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "lamppost_web", "run"], env=child_env(tmp_path), capture_output=True, text=True,
        timeout=BOUND, cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "usage" in result.stderr
