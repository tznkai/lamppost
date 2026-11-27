# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Frozen view models the core builds for a chat adapter to render.

Every field holds data or a reason key, never text. The adapter turns these into messages.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeAlias

from lamppost.domain.cards import Card
from lamppost.domain.resolver import CardStatus
from lamppost.ports import PowerAction


@dataclass(frozen=True)
class NextSession:
    session_id: int
    starts_at: int
    going: int
    has_location: bool  # the adapter finds the jump link from its own binding for session_id


@dataclass(frozen=True)
class ServerCard:
    card: Card
    status: CardStatus | None
    next_action: PowerAction | None
    requested: int  # open wake requests
    next_session: NextSession | None
    scope_sub_id: int | None  # None: the home card or a redirect copy; set: a local/both copy's own scope
    as_of: int  # unix seconds the view was built at


@dataclass(frozen=True)
class BoardEntry:
    card: Card
    status: CardStatus | None


@dataclass(frozen=True)
class Board:
    entries: tuple[BoardEntry, ...]  # in board order
    requested: Mapping[int, int]  # card id -> open wake requests
    as_of: int


View: TypeAlias = ServerCard | Board
