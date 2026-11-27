# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The per-card asyncio locks that serialise every send, edit and store for a card."""

from __future__ import annotations

import asyncio


class CardLocks:
    """One asyncio.Lock per card id, shared by the commands and the poller."""

    def __init__(self) -> None:
        self._locks: dict[int, asyncio.Lock] = {}

    def get(self, card_id: int) -> asyncio.Lock:
        return self._locks.setdefault(card_id, asyncio.Lock())
