# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Environment-variable parsers shared by the process configs (the Fluxer adapter and the web applet). Pure.

A parse error names its variable and never its value: the message is the only text a caller shows.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lamppost.stats.template import ASCII_WHITESPACE

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
POSITIVE_INT = re.compile(r"[1-9][0-9]{0,9}")


class ConfigParseError(ValueError):
    """Message names the variable, never its value."""


def opt(env: Mapping[str, str], name: str) -> str | None:
    # ASCII whitespace only: str.strip() would also drop control characters such as \x1c, which are values.
    value = env.get(name, "").strip(ASCII_WHITESPACE)
    return value or None


def positive_int(env: Mapping[str, str], name: str, default: str) -> int:
    raw = opt(env, name) or default
    if not POSITIVE_INT.fullmatch(raw):
        raise ConfigParseError(f"{name} must be a positive integer")
    return int(raw)


def zone(env: Mapping[str, str], name: str) -> ZoneInfo:
    raw = opt(env, name)
    if raw is None:
        raise ConfigParseError(f"{name} is required")
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ConfigParseError(f"{name} must be an IANA time zone name") from None


def log_level(env: Mapping[str, str]) -> str:
    raw = (opt(env, "LOG_LEVEL") or "INFO").upper()
    if raw not in LOG_LEVELS:
        raise ConfigParseError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
    return raw
