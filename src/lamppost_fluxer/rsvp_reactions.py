# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RSVP reaction emoji and how a reaction reads as a choice. The engine is `lamppost.domain.rsvp`."""

from __future__ import annotations

from lamppost.domain.rsvp import Choice

GOING_EMOJI = "✅"
MAYBE_EMOJI = "❔"
NO_EMOJI = "❌"
RSVP_EMOJI: tuple[str, ...] = (GOING_EMOJI, MAYBE_EMOJI, NO_EMOJI)   # seed order
_BY_EMOJI: dict[str, Choice] = {GOING_EMOJI: "going", MAYBE_EMOJI: "maybe", NO_EMOJI: "no"}


def choice_for(name: str) -> Choice | None:
    return _BY_EMOJI.get(name.replace("\ufe0f", ""))
