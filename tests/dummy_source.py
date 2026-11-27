# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A whole game-source plugin in one module, for the AC2.5 end-to-end test. It imports only the core port."""

from __future__ import annotations

from lamppost.ports import PlayerCounts, ProbeDetails, ProbeResult


class DummyProbe:
    kind = "dummy"

    async def probe(self, host: str, port: int, timeout: float) -> ProbeResult:
        return ProbeResult(PlayerCounts(3, 10), ProbeDetails())
