# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer side of the core's server tick. `FluxerChat` implements the chat port: it renders each view, posts, edits
and reposts the messages, remembers their ids through `bindings`, seeds their reactions after the card lock is released,
and sends the admins' DMs. Everything decided (what a card shows, which copy is paused) comes in from the core.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import aiohttp

from fluxer_client.rest import FluxerHTTPError, FluxerREST
from lamppost.domain import cards, subscriptions
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Delivery, Notice, PlaceRef, RoleRef, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import Board, ServerCard, SessionView
from lamppost_fluxer import bindings, mirrors, notify, render, report_sink, text
from lamppost_fluxer.card_commands import TEXT_CHANNEL_TYPE, VOICE_CHANNEL_TYPE, Delete, channel_name, delete_posted
from lamppost_fluxer.config import Config
from lamppost_fluxer.games import GamesGuild
from lamppost_fluxer.seeding import Seeder, follow_for, has_play_now_target, has_session_channel, wanted_emoji
from lamppost_fluxer import session_chat
from lamppost_fluxer.session_chat import SessionChat
from lamppost_fluxer.status_text import next_action_text

# The chat side logs under the poller's logger, so a level set for the poller covers the sends and DMs made for it.
log = logging.getLogger("lamppost_fluxer.poller.chat")

# Every MESSAGE_DELETE the bot sees is recorded, from any channel, and only the most recent _DELETED_CAP are kept.
# A record only matters for a store still in flight, which needs a delete from the window between its send and its
# commit. That window is short, so the most recent few hundred deletes cover it.
_DELETED_CAP = 256

# The replaced boards whose delete failed and is still retried by each check. The oldest is dropped past this count.
_STALE_BOARD_CAP = 10

_Seed = tuple[str, str, str, str | None]  # (channel, message, "card" or "copy", the copy's community)


@dataclass(frozen=True)
class _BoardState:
    """The stored board as the adapter reads it. Every field is None when no board is stored."""
    channel_id: str | None
    message_id: str | None
    content_hash: str | None


class FluxerChat:
    """The Fluxer adapter behind `lamppost.ports.ChatAdapter`: the server cards and copies, and the summary board."""

    name = notify.CHAT
    # The notices that go to an admin as a plain DM each, with no DM backoff. The session wording lives in `SessionChat`.
    ADMIN_NOTICES = session_chat.ADMIN_NOTICES

    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, games_guild: GamesGuild,
                 seeder: Seeder | None, clock: Callable[[], float], kick: Callable[[], None]) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._games_guild = games_guild
        self._seeder = seeder                      # None: no reactions are seeded
        self._clock = clock
        self._kick = kick
        # Each card's surfaces posted in the current publish. Filled under the card's lock, and flushed by `after_publish`
        # once the lock is released, so seeding never holds it. A publish cancelled before its `after_publish` leaves its
        # jobs here; the next `after_publish` for that card seeds them with its own.
        self._to_seed: dict[int, list[_Seed]] = {}
        self._names_checked: dict[int, float] = {}
        self._deleted: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._warned_no_channel = False
        # The board. Startup arms the check, so the first tick checks the board once.
        self.board_armed = True
        self.repost_due: float | None = None       # the debounced re-post's due time, cutting the run loop's wait short
        self.stale_boards: list[tuple[str, str]] = []   # replaced boards whose delete failed, retried by each check
        self._board_channel: str | None = None     # the stored board's channel, once read: a moved GAMES_CHANNEL_ID never moves it
        self._last_repost = float("-inf")
        self._may_post_board = True                # False when this tick's stored-board read failed: no new board this tick
        self._sessions: SessionChat | None = None  # the session surfaces and notices; set before the loop starts

    @property
    def due(self) -> float | None:
        """When the board's debounced re-post is due, or None. `Poller` shortens its wait to reach it."""
        return self.repost_due

    @property
    def deleted(self) -> OrderedDict[tuple[str, str], None]:
        return self._deleted

    def set_sessions(self, sessions: SessionChat) -> None:
        """Hands the session surfaces and notices to this adapter. Called once, before the loop starts."""
        self._sessions = sessions

    async def before_tick(self, servers: Sequence[cards.Card]) -> None:
        """Reads the stored board first, so the tick knows whether it may post a new board, then re-reads the name of each
        verified channel link, outside any card lock. A failed check for one card is logged, and the other cards are still
        checked."""
        if self._config.games_channel_id is not None:
            self._may_post_board = await self._read_board() is not None
        live_ids = {card.id for card in servers}
        for card_id in [card_id for card_id in self._names_checked if card_id not in live_ids]:
            del self._names_checked[card_id]
        for card in servers:
            try:
                await self._refresh_names(card)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one card's failed name check must not stop the others
                log_event(log, "card_poll_failed", level=logging.WARNING, card_id=card.id,
                          reason=type(exc).__name__)

    async def after_publish(self, card_id: int) -> None:
        """Seeds the reactions of the surfaces this publish posted. Runs after the card's lock is released, so a 429
        retry in the seeding never stalls the card's next publish."""
        jobs = self._to_seed.pop(card_id, [])
        if not jobs:
            return
        fresh = await self._db.run(lambda c: cards.get_by_id(c, card_id))
        if fresh is None:
            return
        for channel_id, message_id, kind, guild_id in jobs:
            await self.seed_surface(fresh, channel_id, message_id, kind, guild_id)

    async def update(self, surface: SurfaceRef, view: Any) -> ShowOutcome:
        if surface.kind == "session" or isinstance(view, SessionView):
            return await self._session_surface(lambda s: s.update(surface, view))
        if isinstance(view, Board):
            return await self._update_board(surface, view)
        if not isinstance(view, ServerCard):
            return ShowOutcome.FAILED
        if surface.kind == "server":
            return await self._update_home(surface.object_id, view)
        if surface.kind == "copy" and surface.scope_sub_id is not None:
            return await self._update_copy(surface.scope_sub_id, view)
        return ShowOutcome.FAILED

    async def show(self, surface: SurfaceRef, view: Any) -> ShowOutcome:
        if surface.kind == "session" or isinstance(view, SessionView):
            return await self._session_surface(lambda s: s.show(surface, view))
        raise NotImplementedError("show is not used by the server tick yet")

    async def retire(self, surface: SurfaceRef) -> ShowOutcome:
        """Deletes one surface's messages and says what came of it. A session goes to `SessionChat`. A "mirror" deletes
        every mirror message of a copy and then its rows, whatever the deletes returned: OK when all are gone, FAILED when
        any is left. A "copy" or "server" deletes the message its binding holds: GONE when deleted, already a 404, or never
        stored, FORBIDDEN on a 403 (the message stays), FAILED on any other failure. The binding rows stay; the core's
        store forgets them in its own transaction."""
        if surface.kind == "session":
            return await self._session_surface(lambda s: s.retire(surface))
        if surface.kind == "mirror":
            return await self._retire_mirrors(surface.object_id)
        if surface.kind == "copy" and surface.scope_sub_id is not None:
            return await self._retire_copy(surface.scope_sub_id)
        if surface.kind == "server":
            return await self._retire_card(surface.object_id)
        raise NotImplementedError(f"retire does not handle the {surface.kind!r} surface")

    async def _retire_mirrors(self, sub_id: int) -> ShowOutcome:
        rows = await self._db.run(lambda c: mirrors.for_sub(c, sub_id))
        all_gone = True
        for mirror in rows:
            if not await self._delete_mirror(sub_id, mirror.channel_id, mirror.message_id):
                all_gone = False
        await self._db.run(lambda c: mirrors.delete_for_sub(c, sub_id))
        return ShowOutcome.OK if all_gone else ShowOutcome.FAILED

    async def _delete_mirror(self, sub_id: int, channel_id: str, message_id: str) -> bool:
        """True when the mirror message is deleted or already gone. False when it is left behind."""
        try:
            await self._rest.delete_message(channel_id, message_id)
        except FluxerHTTPError as exc:
            if exc.status == 404:
                return True
            log_event(log, "mirror_delete_failed", level=logging.WARNING, channel_id=channel_id, sub_id=sub_id,
                      reason=type(exc).__name__)
            return False
        except Exception as exc:  # noqa: BLE001 - a failed delete is logged and the message counts as left
            log_event(log, "mirror_delete_failed", level=logging.WARNING, channel_id=channel_id, sub_id=sub_id,
                      reason=type(exc).__name__)
            return False
        return True

    async def _retire_copy(self, sub_id: int) -> ShowOutcome:
        outcome = await self._retire_copy_message(sub_id)
        await report_sink.retire_copy_fallback(self._db, self._rest, sub_id)
        return outcome

    async def _retire_copy_message(self, sub_id: int) -> ShowOutcome:
        sub = await self._db.run(lambda c: subscriptions.get_by_id(c, sub_id))
        copy = await self._db.run(lambda c: bindings.copy_message(c, sub_id))
        if sub is None or copy is None:
            return ShowOutcome.GONE
        return _posted_outcome(await delete_posted(self._rest, sub.channel_id, copy.message_id))

    async def _retire_card(self, card_id: int) -> ShowOutcome:
        outcome = await self._retire_card_message(card_id)
        await report_sink.retire_home_fallback(self._db, self._rest, card_id)
        return outcome

    async def _retire_card_message(self, card_id: int) -> ShowOutcome:
        posted = await self._db.run(lambda c: bindings.card_message(c, card_id))
        if posted is None:
            return ShowOutcome.GONE
        return _posted_outcome(await delete_posted(self._rest, posted.channel_id, posted.message_id))

    async def _session_surface(self, call: Callable[[SessionChat], Awaitable[ShowOutcome]]) -> ShowOutcome:
        """A session surface goes to `SessionChat`. Without one wired, nothing is shown."""
        if self._sessions is None:
            return ShowOutcome.FAILED
        return await call(self._sessions)

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        """One DM to exactly this actor, with the wording for the notice's reason. The text is read inside the guard too:
        a failed read for one notice must not stop the notices to the other admins that the caller still has to send."""
        if notice.reason.startswith("session_"):
            if self._sessions is None:
                return Delivery.UNDELIVERABLE
            return await self._sessions.notify(actor, notice)
        failed_event = "notice_failed"
        try:
            found = await self._notice_text(notice)
            if found is None:
                return Delivery.UNDELIVERABLE
            content, failed_event = found
            dm = await self._rest.open_dm(actor.id)
            await self._rest.send_message(dm, content=content, allowed_mentions={"parse": []})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one admin's failed DM must not stop the other admins' DMs
            log_event(log, failed_event, level=logging.WARNING, user_id=actor.id, reason=type(exc).__name__)
            return Delivery.UNDELIVERABLE
        return Delivery.DELIVERED

    async def followers(self, place: PlaceRef, role: RoleRef) -> list[ActorRef]:
        raise NotImplementedError("followers is not used by the server tick yet")

    async def announce(self, place: PlaceRef, notice: Notice) -> Delivery:
        """Posts the weekly announcement with no mentions. A message in the games channel arms the board check, as any
        message there does, so the board is posted again below it. Any other notice is UNDELIVERABLE, and so is a failed
        post, which is logged with the channel id and the exception type only."""
        if notice.reason != "weekly_stats_updated":
            return Delivery.UNDELIVERABLE
        try:
            await self._rest.send_message(place.id, content=text.WEEKLY_STATS_UPDATED.format(
                servers=notice.counts["servers"]), allowed_mentions={"parse": []})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed announcement is logged; the report it follows still stands
            log_event(log, "weekly_announce_failed", level=logging.WARNING, channel_id=place.id,
                      reason=type(exc).__name__)
            return Delivery.UNDELIVERABLE
        if place.id == self._config.games_channel_id:
            self.on_games_message(place.id)   # arms the board check exactly as a message in the games channel does
        return Delivery.DELIVERED

    async def seed_surface(self, card: cards.Card, channel_id: str, message_id: str, kind: str,
                           guild_id: str | None, message: dict[str, Any] | None = None) -> None:
        """Seeds the bot's reactions on one surface of a card: its card message ("card") or a copy ("copy"). Callers hold
        no card lock. It does nothing while seeding is off for the card, and `message` is a payload already fetched. It
        never raises: a failure, a database error included, is logged with the card id and the exception type, and the
        caller goes on to the next surface."""
        if self._seeder is None:
            return
        try:
            if not await self._seeder.enabled_for(card.id):
                return
            home = await self._is_home(kind, guild_id)
            sub, has_role = await self._copy_scope(kind, message_id)
            play_now = has_play_now_target(card, self._config, surface_kind=kind, home=home, sub=sub)
            session = has_session_channel(card, self._config, surface_kind=kind, home=home, sub=sub)
            wanted = wanted_emoji(card, play_now_target=play_now, session_target=session, poll_target=session,
                                  follow=follow_for(sub, has_role=has_role))
            await self._seeder.seed(channel_id, message_id, wanted, message, card_id=card.id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one surface's failed seeding must not stop the others
            log_event(log, "seed_failed", level=logging.WARNING, card_id=card.id, reason=type(exc).__name__)

    def remember_deleted(self, channel_id: str, message_id: str) -> None:
        # Insertion order decides eviction. A repeated delete does not move its entry, since a message is deleted once.
        self._deleted[(channel_id, message_id)] = None
        while len(self._deleted) > _DELETED_CAP:
            self._deleted.popitem(last=False)

    async def undo_if_deleted(self, channel_id: str, message_id: str) -> bool:
        """A message that was deleted before its id was stored is forgotten, and it is posted again. Returns whether it
        was forgotten."""
        if (channel_id, message_id) not in self._deleted:
            return False
        if await self._db.run(lambda c: clear_posted(c, channel_id, message_id)):
            self._kick()
            return True
        return False

    async def _update_home(self, card_id: int, view: ServerCard) -> ShowOutcome:
        channel_id = self._config.games_channel_id
        if channel_id is None:
            if not self._warned_no_channel:
                self._warned_no_channel = True
                log_event(log, "games_channel_unset", level=logging.WARNING)
            return ShowOutcome.OK
        try:
            embed = await self._render_for(view, scope=None, jump=True)
            posted = await self._db.run(lambda c: bindings.card_message(c, card_id))
            await self._sync(card_id, post_channel=channel_id,
                             edit_channel=None if posted is None else posted.channel_id,
                             message_id=None if posted is None else posted.message_id,
                             stored_hash=None if posted is None else posted.rendered_hash,
                             rendered=render.rendered_hash(embed), payload=render.card_message(embed))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - logged here; the copies of this card still run
            log_event(log, "card_poll_failed", level=logging.WARNING, card_id=card_id, reason=type(exc).__name__)
            return ShowOutcome.FAILED
        return ShowOutcome.OK

    async def _update_copy(self, sub_id: int, view: ServerCard) -> ShowOutcome:
        sub = await self._db.run(lambda c: subscriptions.get_by_id(c, sub_id))
        if sub is None:
            return ShowOutcome.FAILED
        try:
            home = await self._is_home("copy", sub.guild_id)
            scope = sub if view.scope_sub_id is not None else None
            # A copy in the games community links its own next session, and a far copy shows the same line unlinked.
            embed = await self._render_for(view, scope=scope, jump=scope is not None or home)
            stored = await self._db.run(lambda c: bindings.copy_message(c, sub.id))
            await self._sync(view.card.id, post_channel=sub.channel_id, edit_channel=sub.channel_id,
                             message_id=None if stored is None else stored.message_id,
                             stored_hash=None if stored is None else stored.content_hash,
                             rendered=render.rendered_hash(embed), payload=render.card_message(embed),
                             sub_id=sub.id, guild_id=sub.guild_id)
        except asyncio.CancelledError:
            raise
        except FluxerHTTPError as exc:
            if exc.status == 403:
                return ShowOutcome.FORBIDDEN
            if exc.status == 404:
                return ShowOutcome.GONE
            _subscription_failed(view.card.id, sub.channel_id, exc)
            return ShowOutcome.FAILED
        except Exception as exc:  # noqa: BLE001 - one copy's failure must not stop the other copies
            _subscription_failed(view.card.id, sub.channel_id, exc)
            return ShowOutcome.FAILED
        return ShowOutcome.OK

    async def _update_board(self, surface: SurfaceRef, view: Board) -> ShowOutcome:
        """Brings the summary board up to date with the cards as the core decided them, then runs the board check: it
        retries replaced boards whose delete failed, and posts a debounced re-post when one is due. The check runs
        whether or not the board itself was brought up to date, as it always has."""
        if surface.kind != "board":
            return ShowOutcome.FAILED
        outcome = ShowOutcome.OK
        try:
            await self._sync_board(view)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed board edit must not stop the poller; the next tick retries
            log_event(log, "board_sync_failed", level=logging.WARNING, reason=type(exc).__name__)
            outcome = ShowOutcome.FAILED
        await self._board_check(view)
        return outcome

    async def _sync_board(self, view: Board) -> None:
        """Posts the board when none is stored, and edits it when its content changed. A stored board stays in the channel
        it was posted in, so its edits go there, whatever GAMES_CHANNEL_ID is now. When this tick's stored-board read
        failed, no new board is posted, though an edit of a stored board still goes ahead."""
        state = await self._db.run(_board_state)
        if state.message_id is None and not self._may_post_board:
            # This tick's first read failed, so this tick posts no board. The next tick reads again and posts one.
            log_event(log, "board_post_deferred", level=logging.WARNING)
            return
        channel_id = state.channel_id if state.channel_id is not None else self._config.games_channel_id
        if channel_id is None:
            return
        payload = await self._board_payload(view, channel_id)
        rendered = render.rendered_hash(payload)
        if state.message_id is None:
            await self._board_post(channel_id, payload)
        elif rendered != state.content_hash:
            await self._board_edit(channel_id, state.message_id, payload, rendered)

    async def _board_payload(self, view: Board, channel_id: str) -> dict[str, Any]:
        # Until a lookup answers, the board's links are plain text.
        guild_id = await self._games_guild.get(channel_id)
        messages = await self._db.run(lambda c: _card_messages(c, [entry.card for entry in view.entries]))
        return render.board_message([(entry.card, entry.status) for entry in view.entries],
                                    games_channel_id=channel_id, games_guild_id=guild_id,
                                    instance_url=self._config.instance_url, requested=view.requested,
                                    messages=messages)

    async def _board_post(self, channel_id: str, payload: dict[str, Any]) -> None:
        sent = await self._rest.send_message(channel_id, embeds=payload["embeds"],
                                             allowed_mentions=payload["allowed_mentions"])
        message_id = sent["id"]
        self._board_channel = channel_id
        self.board_armed = True                  # the new board is checked too: a message below it is noticed
        rendered = render.rendered_hash(payload)
        await self._db.run(lambda c: bindings.set_board_message(c, channel_id, message_id, rendered))
        if await self.undo_if_deleted(channel_id, message_id):
            return  # deleted before its id was stored: forgotten, so it is posted again
        log_event(log, "board_posted")

    async def _board_edit(self, channel_id: str, message_id: str, payload: dict[str, Any], rendered: str) -> None:
        try:
            await self._rest.edit_message(channel_id, message_id, embeds=payload["embeds"],
                                          allowed_mentions=payload["allowed_mentions"])
        except FluxerHTTPError as exc:
            if exc.status != 404:
                raise
            log_event(log, "board_message_recreated")
            await self._board_post(channel_id, payload)
            return
        # Conditional, as for cards: a message deleted during the edit is not written back.
        await self._db.run(lambda c: bindings.set_board_hash_if(c, channel_id, message_id, rendered))

    async def _board_check(self, view: Board) -> None:
        """A check is armed by a post in the board's channel, by a message there, and by startup. An armed check reads the
        newest message; when that isn't the board, a re-post is due `BOARD_REPOST_MIN_INTERVAL_SECONDS` after the last one,
        and a re-post already due is not moved. Once due, the re-post goes ahead. Each check also retries the deletes of
        replaced boards that failed."""
        now = self._clock()
        await self._retry_stale_deletes()
        if self.board_armed:
            self.board_armed = False
            state = await self._read_board()
            if state is None:
                self.board_armed = True          # the read failed: the next tick checks again
                return
            if state.message_id is None or state.channel_id is None:
                return                           # no board stored: the board post arms the next check
            try:
                newest = await self._rest.get_messages(state.channel_id, limit=1)
            except (FluxerHTTPError, aiohttp.ClientError, TimeoutError) as exc:
                log_event(log, "board_check_failed", level=logging.WARNING, channel_id=state.channel_id,
                          reason=type(exc).__name__)
                self.board_armed = True
                return
            if newest and str(newest[0].get("id")) != state.message_id and self.repost_due is None:
                self.repost_due = max(now, self._last_repost + self._config.board_repost_min_interval_seconds)
        if self.repost_due is not None and now >= self.repost_due:
            self.repost_due = None
            self._last_repost = now
            try:
                await self._board_repost(view)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the re-post is retried by the next check, never lost
                log_event(log, "board_repost_failed", level=logging.WARNING, reason=type(exc).__name__)
                self.board_armed = True          # the next tick checks again; the debounce still holds

    async def _board_repost(self, view: Board) -> None:
        """Posts the board again in its channel, then deletes the one it replaces. The new board is stored before the old
        one goes, so a failed delete leaves the old message to be retried, never a second stored board."""
        state = await self._read_board()
        if state is None or state.message_id is None or state.channel_id is None:
            return
        payload = await self._board_payload(view, state.channel_id)
        old_id = state.message_id
        await self._board_post(state.channel_id, payload)
        if not await self.delete_old_board(state.channel_id, old_id):
            self._keep_stale_board(state.channel_id, old_id)

    def _keep_stale_board(self, channel_id: str, message_id: str) -> None:
        """Keeps a replaced board whose delete failed for the next check to retry. The list is capped: past
        `_STALE_BOARD_CAP` the oldest entry is dropped and logged."""
        self.stale_boards.append((channel_id, message_id))
        while len(self.stale_boards) > _STALE_BOARD_CAP:
            dropped_channel, _ = self.stale_boards.pop(0)
            log_event(log, "board_stale_dropped", level=logging.WARNING, channel_id=dropped_channel)

    async def _retry_stale_deletes(self) -> None:
        for channel_id, message_id in list(self.stale_boards):
            if await self.delete_old_board(channel_id, message_id):
                self.stale_boards.remove((channel_id, message_id))

    async def delete_old_board(self, channel_id: str, message_id: str) -> bool:
        """Deletes a board message the poller replaced. The replacement is stored before this runs, so the old id matches
        no stored row and its delete event clears nothing and causes no post. Remembering the id before the delete is a
        backstop: it applies only if the event lands while the old id is still stored. A 404 means it is gone already. A
        403 is refused by Fluxer, and a retry gets the same answer, so it is logged once here and not kept. Returns
        whether no further attempt is needed: the message is gone, or it was refused."""
        self.remember_deleted(channel_id, message_id)
        try:
            await self._rest.delete_message(channel_id, message_id)
        except asyncio.CancelledError:
            raise
        except FluxerHTTPError as exc:
            if exc.status == 404:
                return True
            if exc.status == 403:
                log_event(log, "board_old_delete_refused", level=logging.WARNING, channel_id=channel_id,
                          reason=type(exc).__name__)
                return True
            log_event(log, "board_old_delete_failed", level=logging.WARNING, reason=type(exc).__name__)
            return False
        except Exception as exc:  # noqa: BLE001 - kept for the next check, which retries it
            log_event(log, "board_old_delete_failed", level=logging.WARNING, reason=type(exc).__name__)
            return False
        return True

    async def _read_board(self) -> _BoardState | None:
        """The stored board state. A failed read is logged and gives None, so the caller treats the state as unknown."""
        try:
            state = await self._db.run(_board_state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed read must not stop the tick
            log_event(log, "board_read_failed", level=logging.WARNING, reason=type(exc).__name__)
            return None
        self._board_channel = state.channel_id
        return state

    def on_games_message(self, channel_id: str) -> None:
        """Arms the board check when a message lands in the board's channel. It does not kick the loop: a kick runs a
        whole tick, and a busy channel would probe every server on every message. The check runs on the next scheduled
        tick, which the poller's wait brings forward once a re-post is due."""
        if self._is_board_channel(channel_id):
            self.board_armed = True

    def _is_board_channel(self, channel_id: str) -> bool:
        """Whether a message in `channel_id` concerns the board: the stored board's channel, or the games channel when no
        board is stored (or none has been read yet)."""
        board_channel = self._board_channel if self._board_channel is not None else self._config.games_channel_id
        return channel_id == board_channel

    def _arm_board_for_channel(self, channel_id: str) -> None:
        """A card posted in the board's channel arms the board check: the next check looks at the newest message."""
        if self._is_board_channel(channel_id):
            self.board_armed = True

    async def reconcile_board(self) -> None:
        """Checks the stored board message once, the way cards are checked. A message that is gone is forgotten."""
        state = await self._db.run(_board_state)
        if state.channel_id is None or state.message_id is None:
            return
        try:
            await self._rest.get_message(state.channel_id, state.message_id)
        except FluxerHTTPError as exc:
            if exc.status == 404:
                await self._db.run(lambda c: clear_posted(c, state.channel_id, state.message_id))
            else:
                log_event(log, "board_reconcile_failed", level=logging.WARNING, reason=type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - a failed lookup keeps the stored message
            log_event(log, "board_reconcile_failed", level=logging.WARNING, reason=type(exc).__name__)

    async def _render_for(self, view: ServerCard, *, scope: subscriptions.Subscription | None,
                          jump: bool) -> dict[str, Any]:
        """The embed for one view. `scope` is set for a local or both copy's own scope. `jump` says whether the next
        session's link may be shown: a far copy outside the games community shows the line without it."""
        next_session = None
        if view.next_session is not None:
            next_session = await self._db.run(
                lambda c: render.next_session_for_render(c, view.next_session, scope, jump=jump))
        next_text = None
        if view.next_action is not None:
            next_text = next_action_text(view.next_action, datetime.fromtimestamp(view.as_of, UTC))
        return render.render_embed(view.card, view.status, next_text, instance_url=self._config.instance_url,
                                   requested=view.requested, next_session=next_session)

    async def _notice_text(self, notice: Notice) -> tuple[str, str] | None:
        """The DM wording and the failure event for a notice, or None when the card or copy is gone."""
        if notice.card_id is None:
            return None
        card_id = notice.card_id
        if notice.reason == "probe_alert":
            card = await self._db.run(lambda c: cards.get_by_id(c, card_id))
            return None if card is None else (text.PROBE_ALERT.format(slug=card.slug), "probe_alert_failed")
        if notice.reason in ("copy_paused", "copy_channel_gone") and notice.sub_id is not None:
            sub_id = notice.sub_id

            def read(conn: Any) -> tuple[cards.Card | None, subscriptions.Subscription | None]:
                return cards.get_by_id(conn, card_id), subscriptions.get_by_id(conn, sub_id)

            card, sub = await self._db.run(read)
            if card is None or sub is None:
                return None
            alert = (text.SUBSCRIPTION_PAUSED_ALERT if notice.reason == "copy_paused"
                     else text.SUBSCRIPTION_CHANNEL_GONE_ALERT)
            return alert.format(slug=card.slug, channel_id=sub.channel_id), "subscription_alert_failed"
        return None

    async def _refresh_names(self, card: cards.Card) -> None:
        """Re-reads the name of each verified channel link (every voice slot and every text channel slot), at most once
        per refresh interval. A changed name is written under the card's own link check."""
        links = _verified_links(card)
        if not links:
            return
        now = self._clock()
        last = self._names_checked.get(card.id)
        if last is not None and now - last < self._config.schedule_refresh_seconds:
            return
        self._names_checked[card.id] = now
        for kind, slot, link, channel_type in links:
            await self._refresh_name(card.id, kind, slot, link, channel_type)

    async def _refresh_name(self, card_id: int, kind: str, slot: int, link: cards.ChannelLink,
                            channel_type: int) -> None:
        """Re-reads one link's channel and writes a changed name. `kind` is "voice" or "text_channel", and `slot` is
        that kind's slot."""
        try:
            channel = await self._rest.get_channel(link.channel_id)
        except Exception as exc:  # noqa: BLE001 - a failed name check keeps the stored name
            event = "voice_refresh_failed" if kind == "voice" else "text_channel_refresh_failed"
            log_event(log, event, level=logging.WARNING, card_id=card_id, reason=type(exc).__name__)
            return
        name = channel_name(channel.get("name"))
        if name is None or name == link.channel_name:
            return
        if channel.get("type") != channel_type or str(channel.get("guild_id")) != link.guild_id:
            return
        # Only the name is written, and only while the link still matches the one read: an admin's clear or set that
        # landed during the channel lookup stands.
        if kind == "voice":
            await self._db.run(lambda c: cards.set_voice_name_if(c, card_id, link, name, slot=slot))
        else:
            await self._db.run(lambda c: cards.set_text_channel_name_if(c, card_id, slot, link, name))

    async def _copy_scope(self, kind: str, message_id: str) -> tuple[subscriptions.Subscription | None, bool]:
        """A copy's subscription and whether that subscription has a stored follow role. A card's own message has
        neither, so both come back empty for it."""
        if kind != "copy":
            return None, False

        def read(conn: Any) -> tuple[subscriptions.Subscription | None, bool]:
            sub = bindings.subscription_for_message(conn, message_id)
            return sub, sub is not None and cards.get_subscription_role(conn, sub.id) is not None

        return await self._db.run(read)

    async def _is_home(self, kind: str, guild_id: str | None) -> bool:
        """Whether the surface sits in the games community: every card message does, and a copy does when its community is
        the games channel's. The lookup runs only for a copy."""
        if kind == "card":
            return True
        return guild_id is not None and guild_id == await self._games_guild.get()

    async def _sync(self, card_id: int, *, post_channel: str, edit_channel: str | None, message_id: str | None,
                    stored_hash: str | None, rendered: str, payload: dict[str, Any], sub_id: int | None = None,
                    guild_id: str | None = None) -> None:
        """Posts the message when none is stored, and edits it when its rendering changed. The card's own message and each
        copy both go through here, so they share the post, the edit, the repost after a 404 and the conditional store.
        `sub_id` is the copy's subscription, and None for the card's own message. `guild_id` is a copy's community."""
        if message_id is None or edit_channel is None:
            await self._post(card_id, post_channel, rendered, payload, sub_id=sub_id, guild_id=guild_id)
        elif rendered != stored_hash:
            await self._edit(card_id, edit_channel, message_id, rendered, payload, sub_id=sub_id, guild_id=guild_id)

    async def _post(self, card_id: int, channel_id: str, rendered: str, payload: dict[str, Any], *,
                    sub_id: int | None = None, guild_id: str | None = None) -> None:
        # A repost carries the card's stored heatmap, so a card posted after a weekly edit keeps its image (AC5.7).
        heatmap = await self._db.run(lambda c: bindings.heatmap(c, card_id))
        sent = await self._send_with_heatmap(card_id, channel_id, payload, heatmap, sub_id=sub_id)
        message_id = sent["id"]
        self._arm_board_for_channel(channel_id)
        if sub_id is not None:
            await self._db.run(lambda c: bindings.set_copy_message(c, sub_id, message_id, rendered))
        else:
            await self._db.run(lambda c: bindings.set_card_message(c, card_id, channel_id, message_id, rendered))
        if await self.undo_if_deleted(channel_id, message_id):
            return                              # deleted before its id was stored: forgotten, so nothing to seed
        # Seeded by `after_publish` once the card's lock is released. Posting makes no REST call for this.
        kind = "copy" if sub_id is not None else "card"
        self._to_seed.setdefault(card_id, []).append((channel_id, message_id, kind, guild_id))

    async def _send_with_heatmap(self, card_id: int, channel_id: str, payload: dict[str, Any], heatmap: bytes | None, *,
                                 sub_id: int | None) -> Any:
        """Posts the card's message, with its stored heatmap when there is one. A post the channel refuses as an upload (the
        rule the weekly edit uses) is posted once more as JSON, so the card or copy still comes back without the image. Only
        the upload is dropped: any other refusal raises as before, so a copy is paused for a refusal of the message itself,
        never for an attachment refusal."""
        embeds, allowed = payload["embeds"], payload["allowed_mentions"]
        if heatmap is None:
            return await self._rest.send_message(channel_id, embeds=embeds, allowed_mentions=allowed)
        try:
            return await self._rest.send_message(channel_id, embeds=embeds, allowed_mentions=allowed,
                                                 file=(report_sink.FILENAME, heatmap, report_sink.CONTENT_TYPE))
        except FluxerHTTPError as exc:
            if not report_sink.refused_upload(exc):
                raise
            log_event(log, "card_repost_without_image", level=logging.WARNING, card_id=card_id, channel_id=channel_id,
                      sub_id=report_sink.HOME if sub_id is None else sub_id, code=exc.code)
        return await self._rest.send_message(channel_id, embeds=embeds, allowed_mentions=allowed)

    async def _edit(self, card_id: int, channel_id: str, message_id: str, rendered: str,
                    payload: dict[str, Any], *, sub_id: int | None = None, guild_id: str | None = None) -> None:
        try:
            await self._rest.edit_message(channel_id, message_id, embeds=payload["embeds"],
                                          allowed_mentions=payload["allowed_mentions"])
        except FluxerHTTPError as exc:
            if exc.status != 404:
                raise
            if sub_id is not None:
                log_event(log, "subscription_message_recreated", card_id=card_id, channel_id=channel_id)
            else:
                log_event(log, "card_message_recreated", card_id=card_id)
            await self._post(card_id, channel_id, rendered, payload, sub_id=sub_id, guild_id=guild_id)
            return
        # Conditional: a message deleted while the edit was in flight is not written back. A delete that commits
        # before this write leaves the card without the message, and one that commits after it clears the message,
        # so no undo is needed here.
        if sub_id is not None:
            await self._db.run(lambda c: bindings.set_copy_hash_if(c, sub_id, message_id, rendered))
        else:
            await self._db.run(lambda c: bindings.set_card_hash_if(c, card_id, channel_id, message_id, rendered))


def _posted_outcome(delete: Delete) -> ShowOutcome:
    """The chat port's outcome for one posted message's delete."""
    if delete is Delete.GONE:
        return ShowOutcome.GONE
    return ShowOutcome.FORBIDDEN if delete is Delete.LEFT else ShowOutcome.FAILED


def clear_posted(conn: Any, channel_id: str, message_id: str) -> bool:
    """Forgets a deleted or missing message wherever it is stored: a card's message, a card's copy, or the board's.
    Message ids are unique, so at most one of them matches. Returns whether one was forgotten."""
    if bindings.clear_card_message_if(conn, channel_id, message_id) is not None:
        return True
    if bindings.clear_copy_message_if(conn, channel_id, message_id) is not None:
        return True
    return bindings.clear_board_message_if(conn, channel_id, message_id)


def _board_state(conn: Any) -> _BoardState:
    found = bindings.board_message(conn)
    if found is None:
        return _BoardState(None, None, None)
    return _BoardState(found.channel_id, found.message_id, found.content_hash)


def _card_messages(conn: Any, listed: Sequence[cards.Card]) -> dict[int, bindings.CardMessage]:
    """Where each listed card's message is posted. A card with no message has no entry."""
    messages: dict[int, bindings.CardMessage] = {}
    for card in listed:
        posted = bindings.card_message(conn, card.id)
        if posted is not None:
            messages[card.id] = posted
    return messages


def _verified_links(card: cards.Card) -> list[tuple[str, int, cards.ChannelLink, int]]:
    """Each verified channel link in every voice slot and every text channel slot, with its kind, its slot and the
    channel type it must still have."""
    links: list[tuple[str, int, cards.ChannelLink, int]] = []
    for kind, slots, channel_type in (("voice", card.voices, VOICE_CHANNEL_TYPE),
                                      ("text_channel", card.text_channels, TEXT_CHANNEL_TYPE)):
        for slot, link in enumerate(slots, start=1):
            if link is not None and link.verified:
                links.append((kind, slot, link, channel_type))
    return links


def _subscription_failed(card_id: int, channel_id: str, exc: Exception) -> None:
    log_event(log, "subscription_failed", level=logging.WARNING, card_id=card_id, channel_id=channel_id,
              reason=type(exc).__name__)
