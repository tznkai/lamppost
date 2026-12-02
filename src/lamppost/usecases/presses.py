# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chat-neutral checks on a press, before a use case acts on it: the interaction switches, then the rate limit.
The adapter decides what a reaction is, which surface it is on and whether it is a state change (RSVP, Me Too, a
poll-message action), and it routes those before this gate."""

from __future__ import annotations

from dataclasses import dataclass

from lamppost.domain import interaction_settings
from lamppost.domain.actions import Action
from lamppost.domain.policy import PressLimiter
from lamppost.ports import ActorRef, Done, Outcome, Refused
from lamppost.store.db import Database


@dataclass(frozen=True)
class PressDeps:
    db: Database
    limiter: PressLimiter


async def press_gate(deps: PressDeps, *, actor: ActorRef, card_id: int, action: Action, now: float) -> Outcome:
    """Refused("interactions_off") when the global switch or the card's switch is off, then the press limiter's reason
    (`user_window` or `card_burst`). Only a handled press moves the limiter's windows."""
    switched_on = await deps.db.run(
        lambda c: interaction_settings.enabled(c) and not interaction_settings.card_off(c, card_id))
    if not switched_on:
        return Refused("interactions_off")
    reason = deps.limiter.refusal(actor, card_id, now, action)
    if reason is not None:
        return Refused(reason)
    return Done()
