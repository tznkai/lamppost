# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The timed poll work, as the poller runs it: `PollJobs` in the core (`lamppost.jobs.poll_jobs`) closes the due polls and
sends the halfway reminders. This facade keeps the adapter's constructor and its `due` and `run` API, and gives the core
the adapter's backoff, kick and clock."""

from __future__ import annotations

import time
from collections.abc import Callable

from fluxer_client.rest import FluxerREST
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.jobs.poll_jobs import PollJobs as CorePollJobs
from lamppost.store.db import Database
from lamppost_fluxer.config import Config
from lamppost_fluxer.poll_close import PollCloser
from lamppost_fluxer.poll_deps import make_deps


class PollJobs:
    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, closer: PollCloser, backoff: DmBackoff,
                 clock: Callable[[], float] = time.time, kick: Callable[[], None] = lambda: None) -> None:
        deps = make_deps(db=db, locks=closer.deps.locks, chat=closer.deps.chat, clock=clock, config=config,
                         backoff=backoff, kick=kick)
        self._jobs = CorePollJobs(deps)

    @property
    def due(self) -> float | None:
        """The soonest close or reminder still to come: the poller's wait ends there and never passes it."""
        return self._jobs.due

    async def run(self) -> None:
        """One pass of both jobs. Never raises."""
        await self._jobs.run()
