# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Source A2S_INFO probe built on python-a2s.

python-a2s does not parse the Ship's extra fields, so the game mode is never filled. The player list
(`a2s.aplayers`) is never requested. The import below is the library, not this module: absolute imports
resolve to the top-level package.

Source and GoldSrc servers count their bots in `player_count` and report them again in `bot_count`. The
probe counts people only: the player count less the bots, and never below zero.
"""

from __future__ import annotations

import a2s

from lamppost_sources._probe_util import _count, _detail, _guard
from lamppost_sources.base import PlayerCounts, ProbeDetails, ProbeFailed, ProbeResult


def _people(players: object, bots: object) -> int:
    return max(_count(players) - _count(bots), 0)


class A2SProbe:
    kind = "a2s"

    async def probe(self, host: str, port: int, timeout: float) -> ProbeResult | ProbeFailed:
        async def _run() -> ProbeResult:
            info = await a2s.ainfo((host, port), timeout=timeout)
            return ProbeResult(
                PlayerCounts(_people(info.player_count, info.bot_count), _count(info.max_players)),
                ProbeDetails(
                    map=_detail(info.map_name),
                    version=_detail(getattr(info, "version", None)),  # GoldSrc replies have no version
                    game_mode=None,
                ),
            )

        return await _guard(_run(), timeout, malformed=(a2s.BrokenMessageError,))
