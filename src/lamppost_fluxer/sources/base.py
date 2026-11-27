# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Result types and plugin protocols shared by every source plugin.

The types live in `lamppost.ports`; this module re-exports them so existing imports keep working.
"""

from __future__ import annotations

import re

from lamppost.ports import (  # noqa: F401
    POWER_KINDS,
    HostManager,
    PlayerCounts,
    PowerAction,
    PowerState,
    Probe,
    ProbeDetails,
    ProbeFailed,
    ProbeResult,
    SourceError,
)

DETAIL_MAX = 48
_MC_CODE = re.compile("§.?", re.S)


def sanitize_detail(value: object) -> str | None:
    """Strip Minecraft colour codes and control characters, collapse whitespace, cap at DETAIL_MAX."""
    if not isinstance(value, str):
        return None
    text = _MC_CODE.sub("", value)
    text = "".join(ch for ch in text if ch.isprintable())
    text = " ".join(text.split())
    return text[:DETAIL_MAX] or None
