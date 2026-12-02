# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every REST call on poll content: the poll message, ballot DMs and the reactions on a closed poll.

The games channel is refused before any REST call. Edits are debounced per poll: a change marks the poll message and the
affected ballots dirty, and one task per poll waits `edit_delay` and then edits each dirty message once, skipping a
message whose text has not changed since the bot last sent it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fluxer_client.ids import is_snowflake
from fluxer_client.rest import FluxerHTTPError, FluxerREST
from functools import partial
from lamppost.domain import cards, poll_count, polls
from lamppost_fluxer import bindings, mirrors, notify, poll_members, render, poll_view, text
from lamppost.domain import subscriptions
from lamppost_fluxer.config import Config
from lamppost.store.db import Database
from lamppost.domain.dm_backoff import DmBackoff
from lamppost_fluxer.games import BotIdentity
from lamppost.domain.games_guard import GamesChannelRefused
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Delivery, FollowersUnavailable, Notice, ShowOutcome, SurfaceRef
from lamppost.usecases import polls as uc
from lamppost_fluxer.mirror_post import MirrorPost
from lamppost_fluxer.pacer import ChannelPacer
from lamppost.domain.polls import Ballot, PollView
from lamppost.views import PollView as CorePollView
from lamppost_fluxer.presses import SESSION_EMOJI

log = logging.getLogger(__name__)

POLL_SCHEDULE_EMOJI = SESSION_EMOJI          # the calendar, from presses
POLL_RUNOFF_EMOJI = "\U0001F501"             # the repeat button: starts a runoff


@dataclass
class _Dirty:
    """What a flush must edit: the poll message, and the ballots of `ballots` (or of every ballot when `everyone`)."""
    message: bool = False
    everyone: bool = False
    ballots: set[str] = field(default_factory=set)

    def empty(self) -> bool:
        return not (self.message or self.everyone or self.ballots)


def _canonical(payload: dict[str, Any]) -> str:
    """The text of a payload as the bot compares it: the same content gives the same string."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _reason(exc: Exception) -> str:
    return f"http_{exc.status}" if isinstance(exc, FluxerHTTPError) else type(exc).__name__


@dataclass(frozen=True)
class _Loaded:
    """One poll as the flushes and sends read it: the view, the ballots, and the Fluxer messages bound to them. The
    message is None while the poll is not shown, and a ballot has no entry while its DM was never sent."""
    view: PollView
    ballots: list[Ballot]
    message_id: str | None
    dms: dict[str, bindings.BallotMessage]


def _read_poll(conn: sqlite3.Connection, poll_id: int) -> _Loaded | None:
    view = poll_view.view(conn, poll_id)
    if view is None:
        return None
    return _Loaded(view, polls.ballots(conn, poll_id), bindings.poll_message(conn, poll_id),
                   bindings.ballot_messages(conn, poll_id))


def poll_jump(conn: sqlite3.Connection, poll: polls.Poll, via_sub_id: int | None) -> tuple[str, str, str] | None:
    """The (guild, channel, message) a ballot or reminder links to. A home ballot (no via) links the home poll, or nothing
    while the poll has no message. A far ballot links its subscription's mirror, in that subscription's community, or
    nothing when the mirror is gone. The home poll is never returned for a far ballot: a far ballot has no fallback to a
    home link."""
    if via_sub_id is None:
        message_id = bindings.poll_message(conn, poll.id)
        return None if message_id is None else (poll.guild_id, poll.channel_id, message_id)
    mirror = mirrors.get(conn, "poll", poll.id, via_sub_id)
    sub = subscriptions.get_by_id(conn, via_sub_id)
    if mirror is None or sub is None:
        return None
    return sub.guild_id, mirror.channel_id, mirror.message_id


def session_jump(conn: sqlite3.Connection, session_id: int, sub_id: int) -> tuple[str, str, str] | None:
    """The (guild, channel, message) of a session's mirror in one both subscription, or None when it has none."""
    mirror = mirrors.get(conn, "session", session_id, sub_id)
    sub = subscriptions.get_by_id(conn, sub_id)
    if mirror is None or sub is None:
        return None
    return sub.guild_id, mirror.channel_id, mirror.message_id


def mirror_payload(view: PollView, *, instance_url: str | None,
                   session_jump: tuple[str, str, str] | None) -> dict[str, Any]:
    """The poll message as a both copy shows it: the same render as home, with the session link given by the caller (its
    mirror, or None for plain text). A mirror never gets the home session's jump."""
    return render.render_poll_message(view, instance_url=instance_url, rounds=_rounds(view),
                                      session_jump=session_jump)


def _mirror_state(conn: sqlite3.Connection, poll: polls.Poll) -> tuple[list[mirrors.Mirror],
                                                                       dict[int, tuple[str, str, str] | None]]:
    """The poll's mirrors, and for each subscription the jump to its mirror of the poll's session (None without one)."""
    rows = mirrors.for_object(conn, "poll", poll.id)
    jumps = {row.sub_id: None if poll.session_id is None else session_jump(conn, poll.session_id, row.sub_id)
             for row in rows}
    return rows, jumps


def _rounds(view: PollView) -> poll_count.Rounds | None:
    """A closed runoff's rounds: the instant runoff over the options usable at close, each ballot in its rank order."""
    poll = view.poll
    if not poll.is_runoff or poll.state != "closed" or poll.closed_at is None:
        return None
    usable = poll_count.usable(view.options, now=poll.closed_at)
    ballots: dict[str, list[int]] = {}
    for vote in view.votes:    # the stored order is by rank within each user
        ballots.setdefault(vote.user_id, []).append(vote.option_id)
    return poll_count.instant_runoff(usable, list(ballots.values()))


# The notices whose text is fixed (the reason alone says what to tell).
_FIXED_NOTICE_TEXT: dict[str, str] = {
    "poll_scope_gone": text.POLL_SCOPE_GONE,
    "poll_no_channel": text.POLL_NO_CHANNEL,
    "poll_try_later": text.POLL_TRY_LATER,
    "poll_post_failed": text.POLL_POST_FAILED,
    "poll_too_late": text.POLL_TOO_LATE,
    "poll_runoff_needs_two": text.POLL_RUNOFF_NEEDS_TWO,
}


def _notes_text(counts: Mapping[str, int]) -> str:
    """The notes a presser gets after a start: how many holders were left out by the cap, and that no follow role exists."""
    notes: list[str] = []
    if counts.get("left_out"):
        notes.append(text.POLL_LEFT_OUT.format(n=counts["left_out"]))
    if counts.get("no_role"):
        notes.append(text.POLL_NO_ROLE)
    return "\n".join(notes)


class PollPost:
    """The Fluxer side of the poll use cases (`lamppost.usecases.polls.PollChat`): it shows, edits and notifies the poll
    surfaces, reads the follow-role holders, and makes every REST call on a poll message or ballot."""

    name = notify.CHAT

    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, pacer: ChannelPacer,
                 identity: BotIdentity, backoff: DmBackoff | None = None, edit_delay: float = 5.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 mirror_post: MirrorPost | None = None) -> None:
        """`identity` is required: unseeding removes the bot's own reactions, so wiring must pass the shared
        BotIdentity. Its user id is None until READY; an unseed before then is logged and skipped."""
        self._db = db
        self._rest = rest
        self._config = config
        self._pacer = pacer
        self._backoff = backoff
        self._edit_delay = edit_delay
        self._sleep = sleep
        self._mirror_post = mirror_post   # the both copies' poll mirrors; None leaves them unedited
        self._identity = identity
        self._on_gone: Callable[[int], Awaitable[None]] | None = None
        self._dirty: dict[int, _Dirty] = {}
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._users: dict[int, int] = {}                     # flushes holding or waiting for a poll's lock
        self._last: dict[int, dict[tuple[str, str], str]] = {}   # per poll: the text last sent for each message
        self._mirror_due: dict[int, list[int]] = {}   # per card: the new home polls whose mirrors are not posted yet

    def set_on_gone(self, hook: Callable[[int], Awaitable[None]]) -> None:
        """Called with the poll id when the poll message answers 404 to an edit. Runs after the poll's lock is released."""
        self._on_gone = hook

    async def send_poll(self, channel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Send the first poll message. GamesChannelRefused before any REST call."""
        if channel_id == self._config.games_channel_id:
            raise GamesChannelRefused
        return await self._rest.send_message(channel_id, embeds=payload["embeds"],
                                             allowed_mentions=payload["allowed_mentions"])

    async def delete_unstored(self, channel_id: str, message_id: str) -> None:
        """Deletes a provisional poll message whose row was not stored (a lost race, or a failed insert). Best effort:
        the games channel is refused before any REST call, and a failure is logged, never raised."""
        if channel_id == self._config.games_channel_id:
            log_event(log, "poll_discard_failed", level=logging.WARNING, channel_id=channel_id,
                      reason="games_channel")
            return
        try:
            await self._rest.delete_message(channel_id, message_id)
        except Exception as exc:  # noqa: BLE001 - a failed delete is logged; the caller is not told
            log_event(log, "poll_discard_failed", level=logging.WARNING, channel_id=channel_id, reason=_reason(exc))

    async def send_ballot(self, poll_id: int, user_id: str) -> bool:
        """Render and DM one ballot through notify.dm_user (backoff honoured); store the DM ids or mark dm_failed."""
        loaded = await self._db.run(lambda conn: _read_poll(conn, poll_id))
        if loaded is None:
            return False
        view, ballots = loaded.view, loaded.ballots
        found = next((ballot for ballot in ballots if ballot.user_id == user_id), None)
        if found is None:
            return False
        jump = await self._db.run(lambda conn: poll_jump(conn, view.poll, found.via_sub_id))
        content = self._ballot_content(view, user_id, jump)
        sent = await notify.dm_user(self._rest, user_id, content, backoff=self._backoff)
        if sent is None:
            await self._db.run(lambda conn: polls.mark_dm_failed(conn, poll_id, user_id))
            return False
        channel_id, message_id = sent
        await self._db.run(lambda conn: bindings.set_ballot_message(conn, poll_id, user_id, channel_id=channel_id,
                                                                    message_id=message_id))
        self._remember(poll_id, channel_id, message_id, _canonical({"content": content}))
        return True

    def changed(self, poll_id: int, *, ballots: Iterable[str] | None = None, message: bool = True) -> None:
        """Mark the poll message and ballots dirty (None = every ballot with a DM) and start the poll's task if idle."""
        dirty = self._dirty.setdefault(poll_id, _Dirty())
        if message:
            dirty.message = True
        if ballots is None:
            dirty.everyone = True
        else:
            dirty.ballots.update(ballots)
        task = self._tasks.get(poll_id)
        if task is None or task.done():
            self._tasks[poll_id] = asyncio.create_task(self._run(poll_id))

    async def flush(self, poll_id: int) -> None:
        """Edit the dirty messages now. Holds the poll's lock while editing, and calls the on_gone hook after releasing it."""
        self._users[poll_id] = self._users.get(poll_id, 0) + 1
        gone = False
        try:
            lock = self._locks.setdefault(poll_id, asyncio.Lock())
            async with lock:
                gone = await self._flush_locked(poll_id)
        finally:
            self._users[poll_id] -= 1
            if self._users[poll_id] == 0:
                del self._users[poll_id]
            self._forget_if_idle(poll_id)
        if gone and self._on_gone is not None:
            try:
                await self._on_gone(poll_id)
            except Exception as exc:  # noqa: BLE001 - a failing hook is logged; the flush is already done
                log_event(log, "poll_gone_hook_failed", level=logging.WARNING, poll_id=poll_id,
                          reason=type(exc).__name__)

    async def seed_closed(self, poll_id: int) -> None:
        """Add 📅, and 🔁 for an approval poll, to a closed poll message with a winner (pacer before each)."""
        loaded = await self._db.run(lambda conn: _read_poll(conn, poll_id))
        if loaded is None or loaded.message_id is None:
            return
        view = loaded.view
        if self._refused(view):
            return
        if view.poll.outcome != "winner":
            return
        for emoji in self._emojis(view):
            await self._pacer.wait(view.poll.channel_id)
            try:
                await self._rest.add_reaction(view.poll.channel_id, loaded.message_id, emoji)
            except Exception as exc:  # noqa: BLE001 - a missing seed is logged; the poll stays usable
                log_event(log, "poll_seed_failed", level=logging.WARNING, poll_id=poll_id, reason=_reason(exc))
                return

    async def unseed_closed(self, poll_id: int) -> None:
        """Remove the bot's own 📅/🔁 (used once a closed poll is acted on)."""
        loaded = await self._db.run(lambda conn: _read_poll(conn, poll_id))
        if loaded is None or loaded.message_id is None:
            return
        view = loaded.view
        if self._refused(view):
            return
        bot_id = self._identity.user_id
        if bot_id is None:
            log_event(log, "poll_unseed_skipped", level=logging.WARNING, poll_id=poll_id, reason="no_bot_id")
            return
        for emoji in self._emojis(view):
            await self._pacer.wait(view.poll.channel_id)
            try:
                await self._rest.remove_reaction(view.poll.channel_id, loaded.message_id, emoji, bot_id)
            except Exception as exc:  # noqa: BLE001 - a failed removal is logged; the next emoji is still removed
                if not (isinstance(exc, FluxerHTTPError) and exc.status == 404):
                    log_event(log, "poll_unseed_failed", level=logging.WARNING, poll_id=poll_id, reason=_reason(exc))

    async def remove_reaction(self, poll_id: int, emoji: str, user_id: str) -> None:
        """Removes one user's reaction from a poll message: the presser's own calendar or repeat reaction. The games channel
        is refused before any REST call, the channel's pacer runs first, and a failure is logged and not raised. A 404 means
        the reaction is already gone."""
        loaded = await self._db.run(lambda conn: _read_poll(conn, poll_id))
        if loaded is None or loaded.message_id is None:
            return
        view = loaded.view
        if self._refused(view):
            return
        await self._pacer.wait(view.poll.channel_id)
        try:
            await self._rest.remove_reaction(view.poll.channel_id, loaded.message_id, emoji, user_id)
        except Exception as exc:  # noqa: BLE001 - a failed removal is logged; the poll action is not undone by it
            if not (isinstance(exc, FluxerHTTPError) and exc.status == 404):
                log_event(log, "poll_reaction_remove_failed", level=logging.WARNING, poll_id=poll_id,
                          reason=_reason(exc))

    async def drain(self) -> None:
        """Wait for every pending task (tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    async def aclose(self, *, timeout: float = 5.0) -> None:
        """Shutdown: let pending edits finish for up to `timeout` seconds, then cancel what is left."""
        pending = {task for task in self._tasks.values() if not task.done()}
        if pending:
            _done, still = await asyncio.wait(pending, timeout=timeout)
            for task in still:
                task.cancel()
            if still:
                await asyncio.gather(*still, return_exceptions=True)
        self._dirty.clear()

    # The chat port (`lamppost.usecases.polls.PollChat`) --------------------------------------------------

    async def show(self, surface: SurfaceRef, view: CorePollView) -> ShowOutcome:
        """Posts a new poll's message and binds it to the stored poll. A failed post, or a reply with no valid message id,
        posts nothing that stays; a failed bind deletes the posted message. The core removes the row on a failure. A
        home poll's mirrors are posted later, by `after_publish`, once the card's lock is released."""
        if surface.kind != "poll":
            return ShowOutcome.FAILED
        poll = view.poll
        shown = polls.PollView(poll=poll, card_title=view.card_title, options=view.options, votes=view.votes,
                               recipients=view.recipients, answered=view.answered, reached=0, session_link=None)
        payload = render.render_poll_message(shown, instance_url=self._config.instance_url, provisional=True)
        try:
            sent = await self.send_poll(poll.channel_id, payload)
        except Exception as exc:  # noqa: BLE001 - a failed post is told to the presser by the core; logged by type
            log_event(log, "poll_post_failed", level=logging.WARNING, card_id=poll.card_id, reason=type(exc).__name__)
            return ShowOutcome.FAILED
        message_id = sent.get("id") if isinstance(sent, dict) else None
        if not is_snowflake(message_id):
            log_event(log, "poll_post_failed", level=logging.WARNING, card_id=poll.card_id, reason="bad_message_id")
            return ShowOutcome.FAILED
        try:
            await self._db.run(partial(bindings.set_poll_message, poll_id=poll.id, message_id=message_id))
        except Exception as exc:  # noqa: BLE001 - with no binding the message would never be found: it is deleted
            await self.delete_unstored(poll.channel_id, message_id)
            log_event(log, "poll_store_failed", level=logging.WARNING, card_id=poll.card_id, reason=type(exc).__name__)
            return ShowOutcome.FAILED
        if surface.scope_sub_id is None:
            self._mirror_due.setdefault(poll.card_id, []).append(poll.id)
        return ShowOutcome.OK

    async def update(self, surface: SurfaceRef, view: CorePollView) -> ShowOutcome:
        """A change to a shown poll: its message and ballots are marked dirty, and the debounced flush edits them."""
        if surface.kind != "poll":
            return ShowOutcome.FAILED
        self.changed(surface.object_id)
        return ShowOutcome.OK

    async def closed(self, closed: uc.Closed) -> None:
        """A committed close: the poll and its ballots are flushed at once, so the poll shows as closed without waiting for
        the debounce, and the winner's 📅 and 🔁 are seeded."""
        self.changed(closed.poll_id)
        await self.flush(closed.poll_id)
        if closed.outcome == "winner":
            await self.seed_closed(closed.poll_id)

    async def after_publish(self, card_id: int) -> None:
        """Posts the mirrors of the card's new home polls, once the card lock is released and before their ballots. A
        failure is logged and never fails the poll."""
        pending = self._mirror_due.pop(card_id, [])
        if self._mirror_post is None or not pending:
            return
        card = await self._db.run(lambda c: cards.get_by_id(c, card_id))
        if card is None:
            return
        for poll_id in pending:
            try:
                targets = await self._db.run(lambda c: self._mirror_post.targets(c, card))
                view = await self._db.run(partial(poll_view.view, poll_id=poll_id))
                if view is None:
                    continue
                payload = mirror_payload(view, instance_url=self._config.instance_url, session_jump=None)
                for sub, channel_id in targets:
                    await self._mirror_post.sync(sub=sub, channel_id=channel_id, kind="poll", object_id=poll_id,
                                                 payload=payload)
            except Exception as exc:  # noqa: BLE001 - the home poll is already open; a mirror that fails is logged by type
                log_event(log, "poll_mirror_failed", level=logging.WARNING, poll_id=poll_id,
                          reason=type(exc).__name__)

    async def reminder_text(self, poll_id: int, user_id: str) -> str | None:
        """The reminder's text for one recipient, built from the store; None when the poll or its card is gone."""
        def read(conn: Any) -> str | None:
            poll = polls.get(conn, poll_id)
            return None if poll is None else self._reminder_text(conn, poll, user_id)

        return await self._db.run(read)

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        """A ballot, or one DM with the wording for the notice's reason. Every DM goes through `notify.dm_user` with the
        backoff. A notice whose text cannot be built is logged and not sent."""
        if notice.reason == "poll_ballot":
            if notice.poll_id is None:
                return Delivery.UNDELIVERABLE
            return Delivery.DELIVERED if await self.send_ballot(notice.poll_id, actor.id) else Delivery.UNDELIVERABLE
        try:
            content = await self._db.run(partial(self._content, notice=notice, user_id=actor.id))
        except Exception as exc:  # noqa: BLE001 - one notice's failed text must not stop the others
            if notice.reason == "poll_reminder":
                log_event(log, "poll_job_failed", level=logging.WARNING, kind="remind", poll_id=notice.poll_id,
                          reason=type(exc).__name__)
            else:
                log_event(log, "poll_notice_failed", level=logging.WARNING, reason=type(exc).__name__)
            return Delivery.UNDELIVERABLE
        if content is None:
            return Delivery.UNDELIVERABLE
        sent = await notify.dm_user(self._rest, actor.id, content, backoff=self._backoff)
        return Delivery.DELIVERED if sent is not None else Delivery.UNDELIVERABLE

    async def followers(self, routes: Sequence[uc.FollowRoute]) -> dict[int | None, list[str] | uc.Unreadable]:
        """The holders of each route's role, read once per community for all of its roles. The scope's own route (key None)
        failing raises FollowersUnavailable; a far route that fails is an Unreadable entry, and its reason is logged by the
        core per subscription."""
        holders: dict[int | None, list[str] | uc.Unreadable] = {}
        for route in routes:
            if route.key is None:   # the scope's own role: one read, which a failure refuses (`role_holders` logs it)
                try:
                    holders[None] = await poll_members.role_holders(self._rest, route.place.id, route.role.id)
                except poll_members.MembersUnavailable as exc:
                    raise FollowersUnavailable(poll_members.failure_reason(exc)) from exc
        by_guild: dict[str, list[uc.FollowRoute]] = {}
        for route in routes:
            if route.key is not None:
                by_guild.setdefault(route.place.id, []).append(route)
        for guild_id, members in by_guild.items():   # far roles: one read per community, for all of its roles
            role_ids = [route.role.id for route in members]
            try:
                found = await poll_members.guild_role_holders(self._rest, guild_id, role_ids)
            except poll_members.MembersUnavailable as exc:
                for route in members:
                    holders[route.key] = uc.Unreadable(poll_members.failure_reason(exc))
                continue
            for route in members:
                holders[route.key] = found[route.role.id]
        return holders

    def _content(self, conn: Any, *, notice: Notice, user_id: str) -> str | None:
        """The DM text for one notice, read in the caller's transaction. None when the notice has nothing to say (the
        poll or its card is gone)."""
        reason = notice.reason
        fixed = _FIXED_NOTICE_TEXT.get(reason)
        if fixed is not None:
            return fixed
        if reason == "poll_runoff_too_soon":
            return text.POLL_RUNOFF_TOO_SOON.format(ts=notice.counts["ts"])
        if reason == "poll_notes":
            return _notes_text(notice.counts)
        if reason.startswith("poll_publish_cap_") or reason == "poll_publish_scope" or reason == "poll_publish_post" \
                or reason == "poll_publish_no_channel":
            return self._publish_text(conn, reason, notice.poll_id)
        if notice.poll_id is None:
            return None
        poll = polls.get(conn, notice.poll_id)
        if poll is None:
            return None
        if reason == "poll_already_open":
            return self._linked(conn, poll, text.POLL_ALREADY_OPEN, text.POLL_ALREADY_OPEN_NO_LINK)
        if reason == "poll_runoff_started":
            return self._linked(conn, poll, text.POLL_RUNOFF_STARTED, text.POLL_RUNOFF_STARTED_NO_LINK)
        if reason == "poll_runoff_exists":
            return self._linked(conn, poll, text.POLL_RUNOFF_EXISTS, text.POLL_RUNOFF_EXISTS_NO_LINK)
        if reason == "poll_schedule_runoff_exists":
            return self._linked(conn, poll, text.POLL_SCHEDULE_RUNOFF_EXISTS, text.POLL_SCHEDULE_RUNOFF_EXISTS_NO_LINK)
        if reason == "poll_runoff_scheduled":
            return self._session_linked(conn, poll.session_id, text.POLL_RUNOFF_SCHEDULED,
                                        text.POLL_RUNOFF_SCHEDULED_NO_LINK)
        if reason == "poll_starter_at_cap":
            card = cards.get_by_id(conn, poll.card_id)
            return None if card is None else text.POLL_STARTER_AT_CAP.format(card=render.escape(card.title))
        if reason == "poll_scheduled":
            card = cards.get_by_id(conn, poll.card_id)
            if card is None:
                return None
            ballot = polls.ballot(conn, poll.id, user_id)
            link = self._scheduled_link(conn, notice.session_id, None if ballot is None else ballot.via_sub_id)
            return self._scheduled_text(card.title, link)
        if reason == "poll_reminder":
            return self._reminder_text(conn, poll, user_id)
        return None

    def _publish_text(self, conn: Any, reason: str, poll_id: int | None) -> str | None:
        """The wording for a 📅 session the publish refused, by its reason key (the texts the session flow uses)."""
        if reason == "poll_publish_post":
            return text.SESSION_POST_FAILED
        if reason == "poll_publish_scope":
            return text.SESSION_SCOPE_GONE
        if reason == "poll_publish_no_channel":
            return text.SESSION_NO_CHANNEL
        kind = reason.removeprefix("poll_publish_cap_")
        poll = None if poll_id is None else polls.get(conn, poll_id)
        card = None if poll is None else cards.get_by_id(conn, poll.card_id)
        return None if card is None else text.SESSION_CAP[kind].format(card=render.escape(card.title))

    def _linked(self, conn: Any, poll: polls.Poll, with_link: str, without_link: str) -> str:
        """A text that names a poll by its message link, or the no-link text when the instance URL is not set or the poll
        has no message yet."""
        message_id = bindings.poll_message(conn, poll.id)
        if not self._config.instance_url or message_id is None:
            return without_link
        link = render.jump_link(text.POLL_LINK_LABEL, self._config.instance_url, poll.guild_id, poll.channel_id,
                                message_id)
        return with_link.format(link=link)

    def _session_linked(self, conn: Any, session_id: int | None, with_link: str, without_link: str) -> str:
        """A text that names a scheduled session by its message link, or the no-link text when there is none to name."""
        row = None if session_id is None else conn.execute(
            "SELECT guild_id, channel_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        message_id = None if row is None else bindings.session_message(conn, session_id)
        if not self._config.instance_url or row is None or message_id is None:
            return without_link
        link = render.jump_link(text.SESSION_LINK_LABEL, self._config.instance_url, row[0], row[1], message_id)
        return with_link.format(link=link)

    def _scheduled_link(self, conn: Any, session_id: int | None, sub_id: int | None) -> tuple[str, str, str] | None:
        """The session link a voter reached through `sub_id` gets: the home session for a home voter (None), else the
        session's mirror in that subscription, or None when there is no mirror. A far voter never gets the home link."""
        if session_id is None:
            return None
        if sub_id is not None:
            return session_jump(conn, session_id, sub_id)
        row = conn.execute("SELECT guild_id, channel_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        message_id = bindings.session_message(conn, session_id)
        if row is None or message_id is None:
            return None
        return row[0], row[1], message_id

    def _scheduled_text(self, card_title: str, link: tuple[str, str, str] | None) -> str:
        """The scheduled DM to one voter or the starter: the link to the session that voter sees (the home session, or
        their mirror), or the no-link text when there is no link to give."""
        card = render.escape(card_title)
        if not self._config.instance_url or link is None:
            return text.POLL_SCHEDULED_DM_NO_LINK.format(card=card)
        jump = render.jump_link(text.SESSION_LINK_LABEL, self._config.instance_url, *link)
        return text.POLL_SCHEDULED_DM.format(card=card, link=jump)

    def _reminder_text(self, conn: Any, poll: polls.Poll, user_id: str) -> str | None:
        """The halfway reminder for one recipient, with the link that recipient's ballot gives."""
        card = cards.get_by_id(conn, poll.card_id)
        if card is None:
            return None
        ballot = polls.ballot(conn, poll.id, user_id)
        jump = poll_jump(conn, poll, None if ballot is None else ballot.via_sub_id)
        instance_url = self._config.instance_url
        link = (render.jump_link(text.POLL_LINK_LABEL, instance_url, *jump)
                if instance_url is not None and jump is not None else text.POLL_LINK_LABEL)
        return text.POLL_REMINDER_DM.format(card=render.escape(card.title), link=link, n=poll.id, ts=poll.closes_at)

    # Internals ---------------------------------------------------------------------------------------

    def _refused(self, view: PollView) -> bool:
        """The stored channel is the games channel: refused, logged, and no call is made."""
        if view.poll.channel_id == self._config.games_channel_id:
            log_event(log, "poll_post_refused", level=logging.WARNING, poll_id=view.poll.id, reason="games_channel")
            return True
        return False

    @staticmethod
    def _emojis(view: PollView) -> tuple[str, ...]:
        return (POLL_SCHEDULE_EMOJI,) if view.poll.is_runoff else (POLL_SCHEDULE_EMOJI, POLL_RUNOFF_EMOJI)

    def _ballot_content(self, view: PollView, user_id: str, jump: tuple[str, str, str] | None) -> str:
        """The ballot's text. `jump` is the link the ballot gives: the home poll, the recipient's mirror, or None."""
        zone = self._config.session_time_zone.key
        payload = render.render_poll_ballot(view, user_id=user_id, zone_name=zone,
                                            instance_url=self._config.instance_url, poll_jump=jump)
        return payload["content"]

    def _remember(self, poll_id: int, channel_id: str, message_id: str, canonical: str) -> None:
        self._last.setdefault(poll_id, {})[(channel_id, message_id)] = canonical

    def _unchanged(self, poll_id: int, channel_id: str, message_id: str, canonical: str) -> bool:
        return self._last.get(poll_id, {}).get((channel_id, message_id)) == canonical

    async def _run(self, poll_id: int) -> None:
        """One task per poll: wait the debounce window, flush, and go again while changes keep arriving. A flush that
        raises is logged and ends the task without raising; its marks are restored, so the next change flushes them."""
        try:
            while True:
                await self._sleep(self._edit_delay)
                try:
                    await self.flush(poll_id)
                except Exception as exc:  # noqa: BLE001 - a background task must not raise; the marks are restored
                    log_event(log, "poll_flush_failed", level=logging.WARNING, poll_id=poll_id,
                              reason=type(exc).__name__)
                    return
                dirty = self._dirty.get(poll_id)
                if dirty is None or dirty.empty():
                    return
        finally:
            self._tasks.pop(poll_id, None)
            self._forget_if_idle(poll_id)

    def _forget_if_idle(self, poll_id: int) -> None:
        """Drops a poll's dirty marks and lock only when nothing will use them: no live task, no pending marks, and no
        flush holding or waiting for the lock. A change made during a flush keeps both alive."""
        task = self._tasks.get(poll_id)
        if task is not None and not task.done():
            return
        if self._users.get(poll_id, 0):
            return
        dirty = self._dirty.get(poll_id)
        if dirty is not None:
            if not dirty.empty():
                return
            del self._dirty[poll_id]
        lock = self._locks.get(poll_id)
        if lock is not None and lock.locked():
            return
        self._locks.pop(poll_id, None)

    async def _flush_locked(self, poll_id: int) -> bool:
        """The flush body, run under the poll's lock. Returns True when the poll message answered 404. The marks are
        taken before any I/O, so a flush that raises hands them back (`_restore`) for the next change to flush."""
        dirty = self._dirty.pop(poll_id, None)
        if dirty is None or dirty.empty():
            return False
        try:
            return await self._edit_marked(poll_id, dirty)
        except Exception:
            self._restore(poll_id, dirty)
            raise

    def _restore(self, poll_id: int, dirty: _Dirty) -> None:
        """Merges the marks of a flush that raised back into the poll's pending marks."""
        pending = self._dirty.setdefault(poll_id, _Dirty())
        pending.message = pending.message or dirty.message
        pending.everyone = pending.everyone or dirty.everyone
        pending.ballots |= dirty.ballots

    async def _edit_marked(self, poll_id: int, dirty: _Dirty) -> bool:
        loaded = await self._db.run(lambda conn: _read_poll(conn, poll_id))
        if loaded is None:
            return False
        view = loaded.view
        if self._refused(view):
            return False
        gone = False
        if dirty.message and view.poll.outcome != "removed" and loaded.message_id is not None:
            gone = await self._edit_poll_message(view, loaded.message_id)
        if dirty.message:
            await self._edit_mirrors(view)
        jumps = await self._db.run(lambda conn: {ballot.via_sub_id: poll_jump(conn, view.poll, ballot.via_sub_id)
                                                 for ballot in loaded.ballots})
        for ballot in loaded.ballots:
            dm = loaded.dms.get(ballot.user_id)
            if dm is None:
                continue
            if dirty.everyone or ballot.user_id in dirty.ballots:
                await self._edit_ballot(view, ballot.user_id, dm, jumps[ballot.via_sub_id])
        if view.poll.state == "closed":
            self._last.pop(poll_id, None)   # a later edit re-renders and sends; only the cache is dropped
        return gone

    async def _edit_poll_message(self, view: PollView, message_id: str) -> bool:
        poll = view.poll
        payload = render.render_poll_message(view, instance_url=self._config.instance_url, rounds=_rounds(view),
                                             session_jump=view.session_link)
        canonical = _canonical(payload)
        if self._unchanged(poll.id, poll.channel_id, message_id, canonical):
            return False
        try:
            await self._rest.edit_message(poll.channel_id, message_id, embeds=payload["embeds"],
                                          allowed_mentions=payload["allowed_mentions"])
        except FluxerHTTPError as exc:
            if exc.status == 404:
                log_event(log, "poll_message_gone", level=logging.WARNING, poll_id=poll.id, reason="http_404")
                return True
            log_event(log, "poll_edit_failed", level=logging.WARNING, poll_id=poll.id, reason=_reason(exc))
            return False
        except Exception as exc:  # noqa: BLE001 - a failed edit is logged; the next change edits it again
            log_event(log, "poll_edit_failed", level=logging.WARNING, poll_id=poll.id, reason=_reason(exc))
            return False
        self._remember(poll.id, poll.channel_id, message_id, canonical)
        return False

    async def _edit_mirrors(self, view: PollView) -> None:
        """Edits each stored poll mirror to the current poll. Only stored mirrors are edited, never posted: a mirror
        that answers 404 is dropped by MirrorPost, and the home poll is not closed by it (AC3.8)."""
        if self._mirror_post is None:
            return
        rows, jumps = await self._db.run(lambda conn: _mirror_state(conn, view.poll))
        for row in rows:
            payload = mirror_payload(view, instance_url=self._config.instance_url, session_jump=jumps[row.sub_id])
            try:
                await self._mirror_post.edit_stored(row, payload)
            except Exception as exc:  # noqa: BLE001 - one mirror's failure must not stop the home poll or the others
                log_event(log, "poll_mirror_failed", level=logging.WARNING, poll_id=view.poll.id, sub_id=row.sub_id,
                          reason=type(exc).__name__)

    async def _edit_ballot(self, view: PollView, user_id: str, dm: bindings.BallotMessage,
                           jump: tuple[str, str, str] | None) -> None:
        content = self._ballot_content(view, user_id, jump)
        canonical = _canonical({"content": content})
        channel_id, message_id = dm.channel_id, dm.message_id
        if self._unchanged(view.poll.id, channel_id, message_id, canonical):
            return
        try:
            await self._rest.edit_message(channel_id, message_id, content=content,
                                          allowed_mentions={"parse": []})
        except Exception as exc:  # noqa: BLE001 - one ballot's failed edit must not stop the others
            log_event(log, "poll_ballot_edit_failed", level=logging.WARNING, poll_id=view.poll.id, reason=_reason(exc))
            return
        self._remember(view.poll.id, channel_id, message_id, canonical)
