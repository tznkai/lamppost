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
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from fluxer_client.rest import FluxerHTTPError, FluxerREST
from lamppost.domain import cards, subscriptions
from lamppost.jobs.server_tick import Evaluation
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Delivery, Notice, PlaceRef, RoleRef, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import ServerCard
from lamppost_fluxer import bindings, mirrors, render, sessions, text
from lamppost_fluxer.card_commands import TEXT_CHANNEL_TYPE, VOICE_CHANNEL_TYPE, channel_name
from lamppost_fluxer.config import Config
from lamppost_fluxer.games import GamesGuild
from lamppost_fluxer.seeding import Seeder, follow_for, has_play_now_target, has_session_channel, wanted_emoji
from lamppost_fluxer.status_text import next_action_text

# The chat side logs under the poller's logger, so a level set for the poller covers the sends and DMs made for it.
log = logging.getLogger("lamppost_fluxer.poller.chat")

# Every MESSAGE_DELETE the bot sees is recorded, from any channel, and only the most recent _DELETED_CAP are kept.
# A record only matters for a store still in flight, which needs a delete from the window between its send and its
# commit. That window is short, so the most recent few hundred deletes cover it.
_DELETED_CAP = 256

_Seed = tuple[str, str, str, str | None]  # (channel, message, "card" or "copy", the copy's community)


class FluxerChat:
    """The Fluxer adapter behind `lamppost.ports.ChatAdapter`, for the server cards and copies."""

    name = "fluxer"

    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, games_guild: GamesGuild,
                 seeder: Seeder | None, clock: Callable[[], float], kick: Callable[[], None],
                 on_channel_post: Callable[[str], None]) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._games_guild = games_guild
        self._seeder = seeder                      # None: no reactions are seeded
        self._clock = clock
        self._kick = kick
        self._on_channel_post = on_channel_post    # arms the board check when a card lands in the board's channel
        # Each card's surfaces posted in the current publish. Filled under the card's lock, and flushed by `after_publish`
        # once the lock is released, so seeding never holds it.
        self._to_seed: dict[int, list[_Seed]] = {}
        self._names_checked: dict[int, float] = {}
        self._deleted: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._warned_no_channel = False

    @property
    def due(self) -> float | None:
        """Adapter-side work that sets the wait. The board's repost is still the poller's until the board moves here."""
        return None

    @property
    def pending_seeds(self) -> dict[int, list[_Seed]]:
        return self._to_seed

    @property
    def deleted(self) -> OrderedDict[tuple[str, str], None]:
        return self._deleted

    async def before_tick(self, servers: Sequence[cards.Card]) -> None:
        """Re-reads the name of each verified channel link, outside any card lock. A failed check for one card is logged,
        and the other cards are still checked."""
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

    def drop_seeds(self, card_id: int) -> None:
        """Forgets the seed jobs of a publish that was cancelled, so a later publish seeds nothing stale."""
        self._to_seed.pop(card_id, None)

    async def update(self, surface: SurfaceRef, view: Any) -> ShowOutcome:
        if not isinstance(view, ServerCard):
            return ShowOutcome.FAILED  # the board moves here in a later step
        if surface.kind == "server":
            return await self._update_home(surface.object_id, view)
        if surface.kind == "copy" and surface.scope_sub_id is not None:
            return await self._update_copy(surface.scope_sub_id, view)
        return ShowOutcome.FAILED

    async def show(self, surface: SurfaceRef, view: Any) -> ShowOutcome:
        raise NotImplementedError("show is not used by the server tick yet")

    async def retire(self, surface: SurfaceRef) -> ShowOutcome:
        raise NotImplementedError("retire is not used by the server tick yet")

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        """One DM to exactly this actor, with the wording for the notice's reason."""
        found = await self._notice_text(notice)
        if found is None:
            return Delivery.UNDELIVERABLE
        content, failed_event = found
        try:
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
        raise NotImplementedError("announce is not used by the server tick yet")

    async def render_evaluation(self, evaluation: Evaluation
                                ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[int, dict[str, Any]]]:
        """The embeds one evaluation would send: the home card, the far rendering of it, and each scope's embed. Used
        where a caller wants the rendering itself; the publish renders the same views under the lock."""
        if evaluation.card_view is None:
            return None, None, {}
        embed = await self._render_for(evaluation.card_view, scope=None, jump=True)
        far = await self._render_for(evaluation.card_view, scope=None, jump=False)
        scope_embeds: dict[int, dict[str, Any]] = {}
        for sub_id, view in evaluation.scopes.items():
            sub = await self._db.run(lambda c, sub_id=sub_id: subscriptions.get_by_id(c, sub_id))
            if sub is not None:
                scope_embeds[sub_id] = await self._render_for(view, scope=sub, jump=True)
        return embed, far, scope_embeds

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

    async def _render_for(self, view: ServerCard, *, scope: subscriptions.Subscription | None,
                          jump: bool) -> dict[str, Any]:
        """The embed for one view. `scope` is set for a local or both copy's own scope. `jump` says whether the next
        session's link may be shown: a far copy outside the games community shows the line without it."""
        next_session = None
        if view.next_session is not None:
            link = None
            if jump:
                link = await self._db.run(lambda c: _session_link(c, view.next_session.session_id, scope))
            next_session = render.NextSession(starts_at=view.next_session.starts_at,
                                              going=view.next_session.going, jump=link,
                                              has_location=view.next_session.has_location)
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
        sent = await self._rest.send_message(channel_id, embeds=payload["embeds"],
                                             allowed_mentions=payload["allowed_mentions"])
        message_id = sent["id"]
        self._on_channel_post(channel_id)
        if sub_id is not None:
            await self._db.run(lambda c: bindings.set_copy_message(c, sub_id, message_id, rendered))
        else:
            await self._db.run(lambda c: bindings.set_card_message(c, card_id, channel_id, message_id, rendered))
        if await self.undo_if_deleted(channel_id, message_id):
            return                              # deleted before its id was stored: forgotten, so nothing to seed
        # Seeded by `after_publish` once the card's lock is released. Posting makes no REST call for this.
        kind = "copy" if sub_id is not None else "card"
        self._to_seed.setdefault(card_id, []).append((channel_id, message_id, kind, guild_id))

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


def clear_posted(conn: Any, channel_id: str, message_id: str) -> bool:
    """Forgets a deleted or missing message wherever it is stored: a card's message, a card's copy, or the board's.
    Message ids are unique, so at most one of them matches. Returns whether one was forgotten."""
    if bindings.clear_card_message_if(conn, channel_id, message_id) is not None:
        return True
    if bindings.clear_copy_message_if(conn, channel_id, message_id) is not None:
        return True
    return bindings.clear_board_message_if(conn, channel_id, message_id)


def _session_link(conn: Any, session_id: int, scope: subscriptions.Subscription | None
                  ) -> tuple[str, str, str] | None:
    """The jump link a next-session line shows. A home session links to its own message; in a local or both copy's
    scope a session of that scope links to its own message too, and a home session shown in a both copy links to the
    copy's mirror of it, or to nothing when there is no mirror."""
    session = sessions.get(conn, session_id)
    if session is None:
        return None
    if scope is None or session.scope_sub_id == scope.id:
        return session.guild_id, session.channel_id, session.message_id
    mirror = mirrors.get(conn, "session", session.id, scope.id)
    return None if mirror is None else (scope.guild_id, mirror.channel_id, mirror.message_id)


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
