# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The weekly heatmap on the Fluxer side: the `ReportSink` the core's weekly job calls. For each report it stores the
latest PNG, then makes one multipart edit on the card's own message and on each active copy's message.

A refused weekly edit (403, or 400 or 413 naming the file) falls back to one new image message in the same channel, and the
previous week's fallback is deleted. The fallback is an upload too: a channel that refuses the edit usually refuses it,
and then no image shows there. A 404 means the message is gone: its binding is forgotten, so the next minute tick posts
it again, and the repost carries the stored PNG. Every other failure is logged and that surface is skipped.

Minute edits are not here: they stay JSON in `chat.py` and never send `attachments`, so the image stays.
"""

from __future__ import annotations

import asyncio
import enum
import logging
from collections.abc import Callable, Sequence
from typing import Any

import lamppost_draw
from fluxer_client.rest import FluxerHTTPError, FluxerREST
from lamppost.domain import subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.logs import log_event
from lamppost.store.db import Database
from lamppost.views import WeeklyReport
from lamppost_fluxer import bindings, notify, text
from lamppost_fluxer.config import Config

log = logging.getLogger("lamppost_fluxer.report_sink")

FILENAME = "heatmap.png"
CONTENT_TYPE = "image/png"
ATTACHMENTS: list[dict[str, object]] = [{"id": 0, "filename": FILENAME}]
# Sentinel surface ids. A card's own message is sub_id 0 (the home card), and a copy's is its subscription id.
HOME = 0


class _Surface(enum.Enum):
    """What one weekly edit left on its surface."""
    EDITED = "edited"        # the edit carried the image
    FALLBACK = "fallback"    # the upload was refused and the fallback image was posted
    REFUSED = "refused"      # the upload was refused and the fallback was refused too: no image at all
    NOT_SHOWN = "not_shown"  # the message is gone, or the edit failed for another reason


class FluxerReportSink:
    """The Fluxer output for the weekly report. `publish_weekly` returns how many reports showed the image on at least one
    surface, which the job uses to decide whether to announce."""

    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, locks: CardLocks,
                 arm_board: Callable[[str], None] | None = None) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._locks = locks
        # Called with the channel of each fallback image posted. The bot drops its own MESSAGE_CREATE events, so a
        # fallback in the board's channel would never arm the board check. The chat's `on_games_message` filters to the
        # board's channel itself.
        self._arm_board = arm_board
        # Logged once for this sink, which the composition root builds once per process.
        self._unavailable_logged = False

    async def publish_weekly(self, reports: Sequence[WeeklyReport]) -> int:
        if not lamppost_draw.available():
            self._log_unavailable()
            return 0
        shown = 0
        posted = 0
        failed = 0
        for report in reports:
            try:
                png = lamppost_draw.render_heatmap(report, _labels())
            except lamppost_draw.DrawUnavailable:
                self._log_unavailable()
                return shown
            card_shown, card_posted, card_failed = await self._publish_card(report, png)
            if card_shown:
                shown += 1
            posted += card_posted
            failed += card_failed
        if posted or failed:
            await notify.dm_admins(self._rest, self._config,
                                   text.HEATMAP_FALLBACK_ALERT.format(posted=posted, failed=failed),
                                   failed_event="heatmap_alert_failed")
        log_event(log, "heatmap_published", count=shown)
        return shown

    def _log_unavailable(self) -> None:
        if not self._unavailable_logged:
            self._unavailable_logged = True
            log_event(log, "heatmap_unavailable", level=logging.WARNING)

    async def _publish_card(self, report: WeeklyReport, png: bytes) -> tuple[bool, int, int]:
        """Stores the card's PNG and edits each of its surfaces, under the card's lock. Returns whether any surface shows
        the image, how many surfaces got a fallback image, and how many could not get one."""
        card_id = report.server_id
        async with self._locks.get(card_id):
            await self._db.run(lambda c: bindings.set_heatmap(c, card_id, report.week_start, png))
            surfaces = await self._db.run(lambda c: _surfaces(c, card_id))
            outcomes = [await self._surface(card_id, sub_id, channel_id, message_id, png)
                        for sub_id, channel_id, message_id in surfaces]
        shown = any(outcome in (_Surface.EDITED, _Surface.FALLBACK) for outcome in outcomes)
        return shown, outcomes.count(_Surface.FALLBACK), outcomes.count(_Surface.REFUSED)

    async def _surface(self, card_id: int, sub_id: int, channel_id: str, message_id: str, png: bytes) -> _Surface:
        """One weekly edit, and what it left on the surface."""
        try:
            await self._rest.edit_message(channel_id, message_id, file=(FILENAME, png, CONTENT_TYPE),
                                          attachments=ATTACHMENTS, allowed_mentions={"parse": []})
        except asyncio.CancelledError:
            raise
        except FluxerHTTPError as exc:
            if exc.status == 404:
                await self._db.run(lambda c: _forget_message(c, sub_id, channel_id, message_id))
                return _Surface.NOT_SHOWN
            if refused_upload(exc):
                log_event(log, "heatmap_fallback", level=logging.WARNING, card_id=card_id, sub_id=sub_id,
                          code=exc.code)
                return await self._fall_back(card_id, sub_id, channel_id, png)
            log_event(log, "heatmap_edit_failed", level=logging.WARNING, card_id=card_id, sub_id=sub_id,
                      code=exc.code)
            return _Surface.NOT_SHOWN
        except Exception as exc:  # noqa: BLE001 - one surface's failed edit must not stop the others
            log_event(log, "heatmap_edit_failed", level=logging.WARNING, card_id=card_id, sub_id=sub_id,
                      reason=type(exc).__name__)
            return _Surface.NOT_SHOWN
        # The upload worked, so a fallback left from an earlier week is no longer needed.
        await self._retire_fallback(card_id, sub_id)
        return _Surface.EDITED

    async def _fall_back(self, card_id: int, sub_id: int, channel_id: str, png: bytes) -> _Surface:
        """Posts this week's fallback image in the surface's channel, stores it, then deletes the previous week's. A channel
        that refuses the fallback too gets no image at all: the surface is counted as refused."""
        old = await self._db.run(lambda c: bindings.fallback(c, card_id, sub_id))
        try:
            sent = await self._rest.send_message(channel_id, file=(FILENAME, png, CONTENT_TYPE),
                                                 allowed_mentions={"parse": []})
        except asyncio.CancelledError:
            raise
        except FluxerHTTPError as exc:
            log_event(log, "heatmap_fallback_failed", level=logging.WARNING, card_id=card_id, sub_id=sub_id,
                      code=exc.code)
            return _Surface.REFUSED
        except Exception as exc:  # noqa: BLE001 - the fallback is best effort; the surface is simply not shown
            log_event(log, "heatmap_fallback_failed", level=logging.WARNING, card_id=card_id, sub_id=sub_id,
                      reason=type(exc).__name__)
            return _Surface.REFUSED
        message_id = str(sent["id"])
        await self._db.run(lambda c: bindings.set_fallback(c, card_id, sub_id, channel_id, message_id))
        if old is not None:
            await _delete_fallback(self._rest, old.channel_id, old.message_id)
        if self._arm_board is not None:
            self._arm_board(channel_id)
        return _Surface.FALLBACK

    async def _retire_fallback(self, card_id: int, sub_id: int) -> None:
        old = await self._db.run(lambda c: bindings.fallback(c, card_id, sub_id))
        if old is None:
            return
        await self._db.run(lambda c: bindings.clear_fallback_if(c, card_id, sub_id, old.message_id))
        await _delete_fallback(self._rest, old.channel_id, old.message_id)


async def retire_home_fallback(db: Database, rest: FluxerREST, card_id: int) -> None:
    """Deletes the home card's fallback message and forgets its row, when the card's message is retired. Best effort: a
    failed delete is logged, and the row is forgotten either way."""
    old = await db.run(lambda c: bindings.fallback(c, card_id, HOME))
    if old is None:
        return
    await db.run(lambda c: bindings.clear_fallback_if(c, card_id, HOME, old.message_id))
    await _delete_fallback(rest, old.channel_id, old.message_id)


async def retire_copy_fallback(db: Database, rest: FluxerREST, sub_id: int) -> None:
    """Deletes a copy's fallback message and forgets its row, when the copy is retired. Best effort, as above."""
    rows = await db.run(lambda c: bindings.fallbacks_for_sub(c, sub_id))
    await db.run(lambda c: bindings.clear_fallbacks_for_sub(c, sub_id))
    for row in rows:
        await _delete_fallback(rest, row.channel_id, row.message_id)


async def retire_card_fallbacks(db: Database, rest: FluxerREST, card_id: int) -> None:
    """Deletes every fallback message of a card and forgets their rows, when the card is archived. The archive retires only
    the surfaces that have a stored message, so a copy with none keeps its fallback unless this runs too. Best effort, as
    above."""
    rows = await db.run(lambda c: bindings.fallbacks_for_card(c, card_id))
    await db.run(lambda c: bindings.clear_fallbacks_for_card(c, card_id))
    for row in rows:
        await _delete_fallback(rest, row.channel_id, row.message_id)


# Monday first, the order of the rows the heatmap draws.
_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _labels() -> lamppost_draw.HeatmapLabels:
    weekdays = tuple(text.HEATMAP_WEEKDAYS[key] for key in _WEEKDAY_KEYS)
    return lamppost_draw.HeatmapLabels(weekdays=weekdays, no_data=text.HEATMAP_NO_DATA, legend=text.HEATMAP_LEGEND)


def refused_upload(exc: FluxerHTTPError) -> bool:
    """The one rule for a refused upload, shared by the weekly edit and the card's repost. A 403 is refused for every missing
    permission, so any 403 is a refused upload. A 400 or 413 is one only when its code names the attachment or the file."""
    if exc.status == 403:
        return True
    if exc.status in (400, 413) and exc.code:
        upper = exc.code.upper()
        return "ATTACH" in upper or "FILE" in upper
    return False


def _surfaces(conn: Any, card_id: int) -> list[tuple[int, str, str]]:
    """Each surface with a stored message: the home card (sub_id 0), then each active copy, in the order they were added.
    A paused copy and a copy with no stored message have no entry."""
    found: list[tuple[int, str, str]] = []
    home = bindings.card_message(conn, card_id)
    if home is not None:
        found.append((HOME, home.channel_id, home.message_id))
    for sub in subscriptions.list_active(conn, card_id):
        copy = bindings.copy_message(conn, sub.id)
        if copy is not None:
            found.append((sub.id, sub.channel_id, copy.message_id))
    return found


def _forget_message(conn: Any, sub_id: int, channel_id: str, message_id: str) -> None:
    """A surface whose message is gone: its binding is forgotten, so the next tick posts it again."""
    if sub_id == HOME:
        bindings.clear_card_message_if(conn, channel_id, message_id)
    else:
        bindings.clear_copy_message_if(conn, channel_id, message_id)


async def _delete_fallback(rest: FluxerREST, channel_id: str, message_id: str) -> None:
    """Deletes one fallback message. A 404 means it is gone already. Any other failure is logged and not retried."""
    try:
        await rest.delete_message(channel_id, message_id)
    except asyncio.CancelledError:
        raise
    except FluxerHTTPError as exc:
        if exc.status != 404:
            log_event(log, "heatmap_fallback_delete_failed", level=logging.WARNING, status=exc.status)
    except Exception as exc:  # noqa: BLE001 - a failed delete leaves one image message behind; it is logged
        log_event(log, "heatmap_fallback_delete_failed", level=logging.WARNING, reason=type(exc).__name__)
