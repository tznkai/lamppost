# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web applet's configuration. It reads only the variables the applet needs, through the core's parsers, and never
FLUXER_TOKEN. Every error names its variable and never its value."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from lamppost.config_parse import ConfigParseError, log_level, opt, positive_int, zone
from lamppost.stats.template import DEFAULT_HEATMAP_BLOCKS, Block, parse_template

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = "8086"
DEFAULT_POLL_INTERVAL = "60"
MAX_PORT = 65535


class WebConfigError(ValueError):
    """Message names the variable, never its value."""


@dataclass(frozen=True)
class WebConfig:
    db_path: Path
    session_time_zone: ZoneInfo          # required, as for the bot: the grid folds in this zone
    stats_heatmap_blocks: tuple[Block, ...]
    poll_interval_seconds: int
    bind: str
    port: int
    log_level: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> WebConfig:
        source = os.environ if env is None else env
        try:
            return _read(source)
        except ConfigParseError as exc:
            raise WebConfigError(str(exc)) from None


def _read(env: Mapping[str, str]) -> WebConfig:
    data_dir = Path(opt(env, "DATA_DIR") or "data")
    raw_blocks = opt(env, "STATS_HEATMAP_BLOCKS") or DEFAULT_HEATMAP_BLOCKS
    try:
        blocks = parse_template(raw_blocks)
    except ValueError:      # TemplateError; the value itself is never in the message
        raise WebConfigError("STATS_HEATMAP_BLOCKS must be comma-separated quarter-hour boundaries or HH:MM-HH:MM/<N>m "
                             "ranges, strictly increasing") from None
    port = positive_int(env, "WEB_PORT", DEFAULT_PORT)
    if port > MAX_PORT:
        raise WebConfigError(f"WEB_PORT must be from 1 to {MAX_PORT}")
    bind = opt(env, "WEB_BIND") or DEFAULT_BIND
    if bind != "localhost":
        try:
            ipaddress.ip_address(bind)
        except ValueError:
            raise WebConfigError("WEB_BIND must be an IP address or localhost") from None
    return WebConfig(
        db_path=Path(opt(env, "DB_PATH") or data_dir / "panel.db"),
        session_time_zone=zone(env, "SESSION_TIME_ZONE"),
        stats_heatmap_blocks=blocks,
        poll_interval_seconds=positive_int(env, "POLL_INTERVAL_SECONDS", DEFAULT_POLL_INTERVAL),
        bind=bind,
        port=port,
        log_level=log_level(env),
    )
