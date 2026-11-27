# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may act as an admin. The composition root builds it from configuration; the core only asks it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from lamppost.ports import ActorRef


@dataclass(frozen=True)
class Admins:
    actors: frozenset[ActorRef]

    def is_admin(self, actor: ActorRef) -> bool:
        return actor in self.actors

    def __iter__(self) -> Iterator[ActorRef]:
        return iter(self.actors)
