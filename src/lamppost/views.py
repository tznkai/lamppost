# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Frozen view models the core builds for a chat adapter to render.

Every field holds data or a reason key, never text. The adapter turns these into messages.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias

from lamppost.domain.cards import Card
from lamppost.domain.resolver import CardStatus
from lamppost.ports import ActorRef, PlaceRef, PowerAction, RoleRef

if TYPE_CHECKING:
    # Imported for the annotations only: domain.sessions imports this module, so a runtime import would be circular.
    from lamppost.domain.rsvp import Counts
    from lamppost.domain.sessions import Session
    from lamppost.stats.template import Block

from lamppost.domain.polls import Poll, PollOption, Vote


@dataclass(frozen=True)
class PollView:
    """What a poll message and its ballots show, read from the core store. It holds no message id and no jump link: an
    adapter that renders it looks those up from its own bindings. `recipients` counts the ballots and `answered` the
    ones answered."""
    poll: Poll
    card_title: str
    options: tuple[PollOption, ...]      # position order
    votes: tuple[Vote, ...]
    recipients: int
    answered: int


@dataclass(frozen=True)
class PlayNowCall:
    """What a play-now message shows, for one target. `mention_role` is the one mention the post may make: the follow
    role of its own scope when that role belongs to the target's community, else None (nobody is mentioned).
    `mirrored` marks a home call's target that each both copy mirrors. `community` is the target's community. The
    adapter stores the row (its message id and channel are chat state) and turns the view into a message."""
    card: Card
    status: CardStatus | None
    offers_wake: bool
    state: str                       # "live" | "expired"
    playing_count: int | None      # None when the count could not be read (an ended call may show no count)
    expires_at: int
    created_at: int
    mention_role: RoleRef | None
    presser: ActorRef
    target: PlaceRef
    community: PlaceRef
    mirrored: bool
    play_now_id: int | None = None   # None until the adapter has stored the call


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


@dataclass(frozen=True)
class SessionView:
    """What a session message shows. `going`, `waiting` and `maybe` are in display order. `scrubbed` drops the location;
    `provisional` marks a session not yet shown, so its message has no footer."""
    session: Session
    card: Card
    counts: Counts
    going: tuple[ActorRef, ...]
    waiting: tuple[ActorRef, ...]
    maybe: tuple[ActorRef, ...]
    scrubbed: bool = False
    provisional: bool = False


@dataclass(frozen=True)
class WeeklyReport:
    """One server's weekly heatmap data. `cells` holds count-weighted slot means per (weekday, block), None where no
    slot has data. `busiest` is (weekday, block index), or None when every cell is None. `insufficient_data` is set
    while fewer than seven days have folded into the grid."""
    server_id: int
    title: str
    week_start: str
    blocks: tuple[Block, ...]
    cells: tuple[tuple[float | None, ...], ...]
    busiest: tuple[int, int] | None
    peak: int | None
    hours_played: float
    insufficient_data: bool


View: TypeAlias = ServerCard | Board | SessionView | PollView | PlayNowCall | WeeklyReport
