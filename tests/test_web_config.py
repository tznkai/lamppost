# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's configuration: the variables it reads, their defaults, and errors that name the variable only."""

from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from lamppost.stats.template import DEFAULT_HEATMAP_BLOCKS, parse_template
from lamppost_web.config import WebConfig, WebConfigError

SECRET = "SENTINEL-VALUE-9b2d"
BASE = {"SESSION_TIME_ZONE": "UTC"}


def _env(**overrides: str) -> dict[str, str]:
    return {**BASE, **overrides}


def test_defaults_are_loopback_port_8086_and_the_stats_template():
    config = WebConfig.from_env(_env())
    assert config.bind == "127.0.0.1"
    assert config.port == 8086
    assert config.poll_interval_seconds == 60
    assert config.log_level == "INFO"
    assert config.session_time_zone == ZoneInfo("UTC")
    assert config.stats_heatmap_blocks == parse_template(DEFAULT_HEATMAP_BLOCKS)
    assert config.db_path == Path("data") / "panel.db"


def test_data_dir_moves_the_default_database_and_db_path_overrides_it():
    assert WebConfig.from_env(_env(DATA_DIR="/srv/lp")).db_path == Path("/srv/lp") / "panel.db"
    assert WebConfig.from_env(_env(DATA_DIR="/srv/lp", DB_PATH="/x/y.db")).db_path == Path("/x/y.db")


def test_web_bind_and_port_are_read():
    config = WebConfig.from_env(_env(WEB_BIND="0.0.0.0", WEB_PORT="9000", LOG_LEVEL="warning"))
    assert (config.bind, config.port, config.log_level) == ("0.0.0.0", 9000, "WARNING")
    assert WebConfig.from_env(_env(WEB_BIND="localhost")).bind == "localhost"


def test_the_zone_is_required_because_the_grid_folds_in_it():
    with pytest.raises(WebConfigError) as info:
        WebConfig.from_env({})
    assert str(info.value) == "SESSION_TIME_ZONE is required"


@pytest.mark.parametrize(("name", "value", "message"), [
    ("WEB_PORT", "abc", "WEB_PORT must be a positive integer"),
    ("WEB_PORT", "0", "WEB_PORT must be a positive integer"),
    ("WEB_PORT", "70000", "WEB_PORT must be from 1 to 65535"),
    ("WEB_BIND", "not a host!", "WEB_BIND must be an IP address or localhost"),
    ("POLL_INTERVAL_SECONDS", SECRET, "POLL_INTERVAL_SECONDS must be a positive integer"),
    ("STATS_HEATMAP_BLOCKS", "02:10", None),
    ("SESSION_TIME_ZONE", SECRET, "SESSION_TIME_ZONE must be an IANA time zone name"),
    ("LOG_LEVEL", SECRET, "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL"),
])
def test_a_bad_value_names_its_variable_and_never_echoes_it(name, value, message):
    with pytest.raises(WebConfigError) as info:
        WebConfig.from_env(_env(**{name: value}))
    assert name in str(info.value)
    assert SECRET not in str(info.value)
    if message is not None:
        assert str(info.value) == message


def test_a_bad_heatmap_template_names_the_variable():
    with pytest.raises(WebConfigError) as info:
        WebConfig.from_env(_env(STATS_HEATMAP_BLOCKS="02:10"))
    assert str(info.value).startswith("STATS_HEATMAP_BLOCKS must be")


def test_from_env_reads_the_process_environment_when_none_is_given(monkeypatch):
    monkeypatch.setenv("SESSION_TIME_ZONE", "Europe/Paris")
    monkeypatch.setenv("WEB_PORT", "8100")
    config = WebConfig.from_env()
    assert (config.session_time_zone.key, config.port) == ("Europe/Paris", 8100)
