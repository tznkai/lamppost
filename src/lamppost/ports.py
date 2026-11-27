# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Chat-neutral ports: identity refs, outcome enums, field errors and the game-source port.

Imports nothing from an adapter. Game sources (`lamppost_sources`) and chat adapters implement these types.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, TypeAlias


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
    kind: Literal["server", "copy", "session", "poll", "play_now", "board", "report"]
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


GameSource: TypeAlias = HostManager | Probe
"""An input adapter: a host manager (power state) or a probe (player counts)."""
