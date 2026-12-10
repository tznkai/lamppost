# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chat-neutral half of admin authorization. The adapter decides whether a message is a direct message from a
human and whether its author is an admin's id, then asks this. Logging the denial stays in the adapter."""

from __future__ import annotations

from lamppost.domain.policy import Admins
from lamppost.ports import ActorRef, Done, Outcome, Refused


def admin_command(admins: Admins, *, actor: ActorRef, direct: bool, is_bot: bool) -> Outcome:
    """Done only for a direct message from a human admin. Each other case is refused with its reason key, checked in
    this order: not a direct message, a bot, then not an admin."""
    if not direct:
        return Refused("not_direct")
    if is_bot:
        return Refused("bot")
    if not admins.is_admin(actor):
        return Refused("not_admin")
    return Done()
