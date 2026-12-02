# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wake requests as core use cases: a press opens one request per card and requester, and a close moves a card's open
requests to a closed status and tells each requester once.

Both run under the card's lock, which the caller holds, so the cards they read cannot change under them. The admins' DMs
(the edit-or-new message, which needs the message id in the adapter's binding) and the in-memory signal list are chat
state and stay in the adapter.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from lamppost.domain import cards, wake_requests
from lamppost.domain.resolver import CardStatus, StatusKind
from lamppost.ports import ActorRef, Delivery, Done, Notice, Outcome, Refused
from lamppost.store.db import Database

# The close reason of each closed status. Each requester gets one notice for it.
CLOSE_REASONS = {"ready": "wake_ready", "expired": "wake_expired", "cleared": "wake_cleared"}


class NoticeSink(Protocol):
    """Delivers a notice to one actor. `name` is the adapter's name, which the core uses to build actor refs."""

    name: str

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        ...


@dataclass(frozen=True)
class WakeDeps:
    db: Database
    clock: Callable[[], float]
    chat: NoticeSink


async def press_wake(deps: WakeDeps, *, actor: ActorRef, card_id: int, wake_capable: bool,
                     status: CardStatus | None) -> Outcome:
    """Opens the requester's request on a live card that is asleep and wake-capable. Done when a new row was opened,
    Refused("repeat") when the requester already has one open, Refused("not_live") or Refused("not_wakeable") otherwise.
    The caller decides the signal path and the admins' DMs from the outcome."""
    card = await deps.db.run(lambda c: cards.get_by_id(c, card_id))
    if card is None or card.state != "live":
        return Refused("not_live")
    if not wake_capable or status is None or status.kind is not StatusKind.ASLEEP:
        return Refused("not_wakeable")
    now = int(deps.clock())
    added = await deps.db.run(lambda c: wake_requests.add_open(c, card_id, actor.id, now))
    return Done() if added else Refused("repeat")


async def close_requests(deps: WakeDeps, *, card_id: int, status: str) -> int:
    """Closes every open request of the card as `status` in one transaction, then sends each requester one notice for
    it. Returns the number closed. A second close returns 0 and sends nothing."""
    if status not in wake_requests.CLOSE_STATUSES:
        raise ValueError(status)
    card = await deps.db.run(lambda c: cards.get_by_id(c, card_id))
    if card is None:
        return 0
    now = int(deps.clock())
    user_ids = await deps.db.run(lambda c: wake_requests.close(c, card_id, status, now))
    for user_id in user_ids:
        await deps.chat.notify(ActorRef(deps.chat.name, user_id), Notice(CLOSE_REASONS[status], card_id=card_id))
    return len(user_ids)
