# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The actions a press can stand for. The values are the names the logs have always carried."""

from __future__ import annotations

import enum


class Action(enum.StrEnum):
    WAKE = "wake"
    FOLLOW = "follow"
    PLAY_NOW = "play_now"
    SESSION = "session"
    POLL = "poll"
    RUNOFF = "runoff"
