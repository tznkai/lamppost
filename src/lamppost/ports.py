# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Chat-neutral ports: identity refs, outcome enums, field errors and the game-source port.

Imports nothing from an adapter. Game sources (`lamppost_sources`) and chat adapters implement these types.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol, TypeAlias

if TYPE_CHECKING:
    from lamppost.domain.cards import Card
    from lamppost.domain.sessions import Session
    from lamppost.stats.report import Grid
    from lamppost.stats.timeline import BucketStats
    from lamppost.views import View, WeeklyReport


@dataclass(frozen=True)
class ActorRef:
    """Opaque to the core: stored and compared, never parsed."""

    adapter: str
    id: str


@dataclass(frozen=True)
class PlaceRef:
    """Opaque to the core: stored and compared, never parsed."""

    adapter: str
    id: str


@dataclass(frozen=True)
class RoleRef:
    """Opaque to the core: stored and compared, never parsed."""

    adapter: str
    id: str


@dataclass(frozen=True)
class SurfaceRef:
    kind: Literal["server", "copy", "session", "poll", "play_now", "board", "report", "mirror"]
    object_id: int
    scope_sub_id: int | None = None


class ShowOutcome(enum.StrEnum):
    OK = "ok"
    GONE = "gone"
    FORBIDDEN = "forbidden"
    FAILED = "failed"


class Delivery(enum.StrEnum):
    DELIVERED = "delivered"
    UNDELIVERABLE = "undeliverable"


@dataclass(frozen=True)
class Notice:
    """What the core wants said. `reason` is a reason key; the adapter maps it to wording."""

    reason: str  # e.g. "probe_alert", "copy_paused", "copy_channel_gone"
    card_id: int | None = None
    sub_id: int | None = None
    session_id: int | None = None  # set when the notice concerns a session
    poll_id: int | None = None  # set when the notice concerns a poll
    counts: Mapping[str, int] = field(default_factory=dict, hash=False)  # equality keeps it; a dict cannot be hashed


@dataclass(frozen=True)
class Done:
    object_id: int | None = None
    detail: object = None   # a use case's result for the adapter to act on, e.g. a follow intent; None when there is none


@dataclass(frozen=True)
class Refused:
    reason: str  # reason key; the adapter maps it to wording


Outcome: TypeAlias = Done | Refused


class FollowersUnavailable(Exception):
    """The chat could not read the members who hold a follow role, so no recipients are known. It carries a reason key,
    never a message from the chat library."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ChatAdapter(Protocol):
    """The chat side of the core. Views in, outcomes and notices out; no wording and no message ids."""

    name: str

    @property
    def due(self) -> float | None:
        """Adapter-side work (e.g. a board repost) or None."""
        ...

    async def before_tick(self, servers: Sequence[Card]) -> None:
        """Adapter upkeep, e.g. channel names. Runs outside any card lock."""
        ...

    async def after_publish(self, card_id: int) -> None:
        """Runs after the card lock is released (e.g. the chat's seeding)."""
        ...

    async def show(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        """Always posts."""
        ...

    async def update(self, surface: SurfaceRef, view: View) -> ShowOutcome:
        """Posts when the adapter holds no message for the surface, edits otherwise. No change is OK."""
        ...

    async def retire(self, surface: SurfaceRef) -> ShowOutcome:
        """Deletes the message; a 404 counts as OK."""
        ...

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        ...

    async def followers(self, place: PlaceRef, role: RoleRef) -> list[ActorRef]:
        ...

    async def announce(self, place: PlaceRef, notice: Notice) -> Delivery:
        ...


class Scrubber(Protocol):
    """Edits a due session's message to its closed form before the retention purge deletes its row. Raises on failure;
    the purge logs the failure and deletes the row anyway."""

    async def scrub(self, session: Session) -> None:
        ...


@dataclass(frozen=True)
class ServerSummary:
    """A server the stats outputs can name. `kind` is the probe kind (empty when it has none); never a host."""
    id: int
    title: str
    kind: str


class ReportSink(Protocol):
    """An output for the weekly report. Returns how many of the reports it actually showed, so the job knows whether an
    announcement is worth sending. It may raise; the job logs the failure and goes on."""

    async def publish_weekly(self, reports: Sequence[WeeklyReport]) -> int:
        ...


class StatsReader(Protocol):
    """Read access to the stats for outputs. Synchronous, so a web applet can use it over a read-only connection."""

    def servers(self) -> list[ServerSummary]:
        ...

    def buckets(self, server_id: int, since: int, until: int) -> list[BucketStats]:
        """Buckets starting in [since, until), clamped to the last 14 days."""
        ...

    def grid(self, server_id: int) -> Grid:
        """7 rows of 96 slots, each a (sum, n) cell or None."""
        ...

    def report(self, server_id: int) -> WeeklyReport:
        """The current week's report, built from the grid and the last 14 days of buckets."""
        ...


class CardFieldError(ValueError):
    """A field value is invalid. Carries the field and a rule key; never the value."""

    def __init__(self, field: str, rule: str) -> None:
        super().__init__(f"{field}: {rule}")
        self.field = field
        self.rule = rule


class PowerState(enum.Enum):
    SUSPENDED = "suspended"
    OFFLINE = "offline"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    UNKNOWN = "unknown"


POWER_KINDS = ("start", "stop", "restart", "kill")


@dataclass(frozen=True)
class PowerAction:
    kind: str  # one of POWER_KINDS
    at: datetime  # timezone-aware; keeps the Panel's own offset


@dataclass(frozen=True)
class PlayerCounts:
    online: int
    max: int


@dataclass(frozen=True)
class ProbeDetails:
    map: str | None = None
    version: str | None = None
    game_mode: str | None = None


@dataclass(frozen=True)
class ProbeResult:
    counts: PlayerCounts
    details: ProbeDetails


@dataclass(frozen=True)
class ProbeFailed:
    reason: str  # "timeout" | "refused" | "malformed" | "error"


class SourceError(Exception):
    """Fixed-text failure from a source; carries a reason key, never a body or a library message."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class HostManager(Protocol):
    kind: str

    def validate_ref(self, ref: str) -> str:
        """Return the ref, or raise CardFieldError("manager", rule)."""
        ...

    async def power_state(self, ref: str) -> PowerState:
        """Never raises."""
        ...

    async def next_power_action(self, ref: str, now: datetime | None = None) -> PowerAction | None:
        """May raise SourceError. `now` defaults to wall-clock UTC."""
        ...


class Probe(Protocol):
    kind: str

    async def probe(self, host: str, port: int, timeout: float) -> ProbeResult | ProbeFailed:
        """Never raises."""
        ...


# An input adapter: a host manager (power state) or a probe (player counts).
GameSource: TypeAlias = HostManager | Probe
