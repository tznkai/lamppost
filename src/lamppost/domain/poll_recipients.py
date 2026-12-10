# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Poll recipients, from ids only: the starter, then the holders of each group in route order, capped. Pure."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Recipients:
    user_ids: tuple[str, ...]     # starter first, then holders in route order
    left_out: int                 # holders over the cap
    via: Mapping[str, int] = field(default_factory=dict)   # user id -> the both subscription reached through, if any


def recipients(holders: Sequence[str], *, starter_id: str, cap: int) -> Recipients:
    others = [uid for uid in sorted(set(holders), key=int) if uid != starter_id]
    room = max(cap - 1, 0)
    return Recipients(user_ids=(starter_id, *others[:room]), left_out=max(len(others) - room, 0))


def combined(groups: Sequence[tuple[int | None, Sequence[str]]], *, starter_id: str, cap: int) -> Recipients:
    """The poll's recipients from several groups of holders, in route order: the starter, then each group's holders by
    ascending id. A user already placed by an earlier group keeps the earlier route, so the home group (sub None) wins
    over a both subscription. The cap is applied to that order, so home holders are kept first. `via` maps each kept
    user that came from a subscription group to that subscription's id."""
    seen = {starter_id}
    ordered: list[str] = []
    origin: dict[str, int] = {}
    for sub_id, holders in groups:
        for uid in sorted(set(holders), key=int):
            if uid in seen:
                continue
            seen.add(uid)
            ordered.append(uid)
            if sub_id is not None:
                origin[uid] = sub_id
    kept = ordered[:max(cap - 1, 0)]
    return Recipients(user_ids=(starter_id, *kept), left_out=len(ordered) - len(kept),
                      via={uid: origin[uid] for uid in kept if uid in origin})
