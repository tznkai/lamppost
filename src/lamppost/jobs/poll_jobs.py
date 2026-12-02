# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The timed poll work, run on every poller tick: the polls whose close time has come are closed, and each unanswered
recipient gets one halfway reminder when reminders are on.

A reminder is marked (`polls.mark_reminded_if`) before its notice goes out, so it is never sent twice, and a reminder is
never marked for a closed poll (a close that commits first stops it). A recipient in DM backoff is skipped without being
marked, so the one reminder can still go out if the backoff ends before the close. A poll with no message is neither
closed nor reminded. `due` is the soonest close or reminder still to come, and the poller's wait ends there.
"""

from __future__ import annotations

import logging
from functools import partial

from lamppost.domain import polls
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Delivery, Notice
from lamppost.usecases import polls as uc

log = logging.getLogger(__name__)


class PollJobs:
    def __init__(self, deps: uc.Deps) -> None:
        self._deps = deps
        self.due: float | None = None   # the soonest close or reminder still to come: the poller's wait ends there

    async def run(self) -> None:
        """One pass of both jobs. A failing step is logged and never stops the other step or the poller. `due` is read
        last, whatever the steps did."""
        for step in (self._close_due, self._remind):
            try:
                await step()
            except Exception as exc:  # noqa: BLE001 - one failing job must not stop the others
                log_event(log, "poll_job_failed", level=logging.WARNING, kind=step.__name__.lstrip("_"),
                          reason=type(exc).__name__)
        try:
            self.due = await self._next_due()
        except Exception as exc:  # noqa: BLE001 - no wake-up is kept when none can be read: the poll interval still runs
            self.due = None
            log_event(log, "poll_job_failed", level=logging.WARNING, kind="due", reason=type(exc).__name__)

    async def _close_due(self) -> None:
        """Closes each open poll whose close time has come. One poll's failed close is logged and the other due polls
        still close. The poller is kicked once when any poll closed."""
        deps = self._deps
        now = int(deps.clock())
        due = await deps.db.run(lambda c: [poll for poll in polls.due(c, now) if deps.is_shown(c, poll.id)])
        closed = 0
        try:
            for poll in due:
                try:
                    if await uc.close_poll(deps, poll_id=poll.id) is not None:
                        closed += 1
                except Exception as exc:  # noqa: BLE001 - one poll's failure must not stop the others
                    log_event(log, "poll_job_failed", level=logging.WARNING, kind="close", poll_id=poll.id,
                              reason=type(exc).__name__)
        finally:
            if closed:
                deps.kick()

    async def _remind(self) -> None:
        """Sends each unanswered recipient their one halfway reminder, when reminders are on. A recipient in backoff is
        skipped and left unmarked. Any other recipient is marked first, then sent a `poll_reminder` notice, which the
        chat port delivers with the backoff, so a failed DM is never retried. Logs the poll id and the number sent."""
        deps = self._deps
        if not uc.settings_of(deps).reminders:
            return
        now = int(deps.clock())
        pending = await deps.db.run(lambda c: [(poll, user_id) for poll, user_id in polls.reminder_due(c, now)
                                               if deps.is_shown(c, poll.id)])
        sent: dict[int, int] = {}
        broken: set[int] = set()     # polls whose text failed this pass: their other reminders wait too
        for poll, user_id in pending:
            if poll.id in broken or (deps.backoff is not None and deps.backoff.blocked(ActorRef(deps.chat.name, user_id))):
                continue
            try:
                ready = await deps.chat.reminder_text(poll.id, user_id) is not None
            except Exception as exc:  # noqa: BLE001 - one poll's text must not stop the other polls' reminders
                broken.add(poll.id)
                log_event(log, "poll_job_failed", level=logging.WARNING, kind="remind", poll_id=poll.id,
                          reason=type(exc).__name__)
                continue
            if not ready:
                continue
            if not await deps.db.run(partial(polls.mark_reminded_if, poll_id=poll.id, user_id=user_id)):
                continue
            delivery = await deps.chat.notify(ActorRef(deps.chat.name, user_id),
                                              Notice("poll_reminder", poll_id=poll.id))
            if delivery is Delivery.DELIVERED:
                sent[poll.id] = sent.get(poll.id, 0) + 1
        for poll_id, count in sent.items():
            log_event(log, "poll_reminded", poll_id=poll_id, count=count)

    async def _next_due(self) -> float | None:
        """The soonest time still to come: a close, or a reminder while reminders are on. Only times after the clock now
        count, so work that is due but still pending gives no wake-up, and the poller cannot spin on it."""
        deps = self._deps
        clock_now = deps.clock()
        now = int(clock_now)
        close = await deps.db.run(polls.next_close)
        reminder = (await deps.db.run(partial(polls.next_reminder, now=now))
                    if uc.settings_of(deps).reminders else None)
        pending = [when for when in (close, reminder) if when is not None and when > clock_now]
        return float(min(pending)) if pending else None
