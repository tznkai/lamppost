# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The press handler used in production. `Presses` has already filtered, rate limited and logged each press, and
`Interactions` does what the press asks.

The play-now message goes out through `send_play_now`, the one place that sends it. It is refused before any REST call
when aimed at the games channel, and it mentions only the card's follow role, through `play_now_mentions`.
"""

from __future__ import annotations

import itertools
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fluxer_client.ids import is_snowflake
from fluxer_client.rest import FluxerHTTPError, FluxerREST
from fluxer_client.roles import RoleCache
from lamppost.domain import play_now
from lamppost_fluxer import bindings, follow_roles, mirrors, notify, render, scope, session_presence, text, rsvp_reactions
from lamppost.domain import sessions
from lamppost.domain import rsvp
from lamppost.domain import cards, subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.domain.cards import Card
from lamppost_fluxer.config import Config
from lamppost.store.db import Database
from lamppost.domain.dm_backoff import DmBackoff
from lamppost_fluxer.follow_roles import Toggle
from lamppost_fluxer.games import BotIdentity, GamesGuild
from lamppost.domain.games_guard import GamesChannelRefused
from lamppost.logs import log_event
from lamppost_fluxer.mirror_post import MirrorPost
from lamppost_fluxer.pacer import ChannelPacer
from lamppost_fluxer.presses import PLAY_NOW_EMOJI, WAKE_EMOJI, Action, Press, Surface
from lamppost.domain.resolver import CardStatus
from lamppost.ports import ActorRef, Done, PlaceRef, Refused, ShowOutcome, SurfaceRef
from lamppost.usecases import follow as uc_follow
from lamppost.usecases import play_now as uc_play_now
from lamppost.usecases import sessions as uc
from lamppost.usecases.sessions import Deps, Holder, SessionSurfaces, Tickets
from lamppost_fluxer.seeding import Seeder
from lamppost_fluxer.session_chat import NAME as CHAT_NAME, SessionChat, make_deps
from lamppost_fluxer.wake import WakeRequests
from lamppost.views import PlayNowCall

if TYPE_CHECKING:   # type-only imports: they would otherwise be circular
    from lamppost_fluxer.poll_flow import PollFlow
    from lamppost_fluxer.session_flow import SessionFlow
    from lamppost_fluxer.session_post import SessionPost
    from lamppost.domain.sessions import Session

log = logging.getLogger(__name__)

REACTOR_PAGE = 100   # the largest page the reactor list returns
MAX_REACTOR_PAGES = 20   # the most pages one count reads: at most 2000 reactors are counted
# The RSVP reactions the startup reconcile reads, with the choice each one stands for.
_RSVP_READINGS: tuple[tuple[str, rsvp.Choice], ...] = (
    (rsvp_reactions.GOING_EMOJI, "going"), (rsvp_reactions.MAYBE_EMOJI, "maybe"), (rsvp_reactions.NO_EMOJI, "no"))
_EMOJI_FOR: dict[rsvp.Choice, str] = {choice: emoji for emoji, choice in _RSVP_READINGS}


@dataclass(frozen=True)
class _Holds:
    """Where a user still holds one RSVP emoji, on the messages other than the one a removal came from."""
    home_holds: bool
    mirror_subs: tuple[int, ...]   # the subscriptions whose mirror still holds it, ascending

    @property
    def elsewhere(self) -> bool:
        return self.home_holds or bool(self.mirror_subs)

    @property
    def origin(self) -> int | None:
        """Home wins: None when the home message holds it, else the smallest mirror subscription that does."""
        if self.home_holds or not self.mirror_subs:
            return None
        return self.mirror_subs[0]


def _store_play_now(conn: Any, card: Card, view: PlayNowCall, channel_id: str, message_id: str,
                    scope_sub_id: int | None) -> int:
    """Stores one live play-now post and binds its message in the same transaction, so a stored post always has its
    message. Returns the new post's id."""
    row_id = play_now.add(conn, card_id=card.id, guild_id=view.community.id, channel_id=channel_id,
                          presser_id=view.presser.id, offers_wake=view.offers_wake, now=view.created_at,
                          expires_at=view.expires_at, scope_sub_id=scope_sub_id)
    bindings.set_play_now_message(conn, row_id, message_id)
    return row_id


def play_now_mentions(role_id: str | None) -> dict[str, Any]:
    if role_id is None:
        return {"parse": []}
    return {"parse": [], "roles": [role_id], "replied_user": False}   # one role only, never users or everyone (CLAUDE.md, the mention rule)


def _scope_role_in(scope_: scope.Scope, guild_id: str) -> str | None:
    """The scope's follow role when it belongs to `guild_id`. A role is never mentioned in another community. The core
    makes the decision (`usecases/play_now.mention_role`); this only turns its reference back into the role id."""
    role = uc_play_now.mention_role(CHAT_NAME, scope_, guild_id)
    return None if role is None else role.id


def _failure_fields(exc: Exception) -> dict[str, Any]:
    """The loggable part of a failure: the HTTP status, or else the exception's type name. Never its message text."""
    if isinstance(exc, FluxerHTTPError):
        return {"status": exc.status}
    return {"reason": type(exc).__name__}


class _PlayNowPress:
    """The chat side of one play-now press, made for each press under the card's lock. The core shows it each target; it
    posts the message, stores the row once per successful post, and mirrors a home call's first post. It keeps what it
    posted and what failed, so the press can seed the messages after the lock and answer the presser."""

    name = CHAT_NAME

    def __init__(self, owner: Interactions, card: Card) -> None:
        self._owner = owner
        self._card = card
        self.posted: list[tuple[str, str]] = []          # (channel id, message id) of each message this press posted
        self.mirror_posted: list[tuple[str, str]] = []   # the both-copy mirrors of a home call, posted under the lock
        self.failures: list[Exception] = []
        self.offers_wake = False

    async def show(self, surface: SurfaceRef, view: object) -> ShowOutcome:
        if surface.kind != "play_now" or not isinstance(view, PlayNowCall):
            return ShowOutcome.FAILED
        self.offers_wake = view.offers_wake
        channel_id = view.target.id
        try:
            message_id, row_id = await self._owner._send_and_store(self._card, view, surface.scope_sub_id)
        except Exception as exc:  # noqa: BLE001 - a failed target is logged; another target can still post
            self.failures.append(exc)
            self._owner._log_target_failure(self._card.id, channel_id, exc)
            return ShowOutcome.FAILED
        self.posted.append((channel_id, message_id))
        if view.mirrored:
            self.mirror_posted.extend(await self._owner._post_mirrors(self._card, row_id))
        return ShowOutcome.OK


class _PlayNowEnds:
    """The chat side of an expiry: the core shows each expired call through `update`, and the owner edits its message
    and mirrors. Expiry never posts, so `show` is refused."""

    name = CHAT_NAME

    def __init__(self, owner: Interactions) -> None:
        self._owner = owner

    async def update(self, surface: SurfaceRef, view: object) -> ShowOutcome:
        if surface.kind != "play_now" or not isinstance(view, PlayNowCall) or view.play_now_id is None:
            return ShowOutcome.FAILED
        await self._owner._show_ended(view)
        return ShowOutcome.OK


class Interactions:
    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, locks: CardLocks, games_guild: GamesGuild,
                 seeder: Seeder, pacer: ChannelPacer, identity: BotIdentity, roles: RoleCache,
                 clock: Callable[[], float] = time.time, kick: Callable[[], None] = lambda: None,
                 wake: WakeRequests | None = None,
                 status_of: Callable[[int], CardStatus | None] = lambda _id: None,
                 session_post: SessionPost | None = None, backoff: DmBackoff | None = None,
                 session_flow: SessionFlow | None = None, poll_flow: PollFlow | None = None,
                 mirror_post: MirrorPost | None = None, chat: SessionSurfaces | None = None) -> None:
        self._db = db
        self._wake = wake
        # The both-copy mirrors of play-now calls. MirrorPost holds no state, so one is made when none is passed.
        self._mirror_post = mirror_post if mirror_post is not None else MirrorPost(db=db, rest=rest, config=config)
        self._session_flow = session_flow   # the calendar's DM flow: a 📅 press starts a draft there
        self._poll_flow = poll_flow         # the poll flow: a 🗳️ press starts a poll there
        self._backoff = backoff   # the press replies' DM backoff (dm_user checks it)
        self._rest = rest
        self._config = config
        self._locks = locks
        self._games_guild = games_guild
        self._seeder = seeder
        self._pacer = pacer   # the channel budget for reaction calls: shared with the seeder and the presses
        self._identity = identity
        self._roles = roles
        self._clock = clock
        self._kick = kick
        self._status_of = status_of
        self._follow_deps = follow_roles.FollowDeps(db=db, rest=rest, config=config, roles=roles, identity=identity)
        self._follow_intent_deps = uc_follow.FollowIntentDeps(db=db)
        # (card id, sub id, reason) whose admin alert was sent
        self._follow_alerted: set[tuple[int, int | None, str]] = set()
        self._recount_tickets = itertools.count(1)           # one ticket per Me Too recount, taken before its reactor reads
        self._recount_applied: dict[str, int] = {}           # play-now message id -> ticket of the newest recount shown
        self._session_post = session_post
        self._tickets = Tickets()   # one ticket per committed RSVP change; the newest one's edit is the one that shows
        self._session_deps: Deps | None = None
        if session_post is not None:
            session_chat = chat if chat is not None else SessionChat(db=db, rest=rest, config=config,
                                                                     session_post=session_post, backoff=backoff)
            self._session_deps = make_deps(db=db, locks=locks, chat=session_chat, config=config, clock=clock,
                                           tickets=self._tickets)
        self._end_deps = uc_play_now.PlayNowEndDeps(
            db=db, clock=clock, chat=_PlayNowEnds(self), locks=locks, count_playing=self._count_for_end,
            targets_locked=self.reaction_targets, clear_after_lock=self.clear_reactions)

    async def handle(self, press: Press) -> None:
        match press.action:
            case Action.WAKE:
                await self.wake(press)
            case Action.FOLLOW:
                await self.follow(press)
            case Action.PLAY_NOW:
                await self.play_now(press)
            case Action.SESSION:
                await self.session(press)
            case Action.POLL:
                await self.poll(press)

    async def session(self, press: Press) -> None:
        """A calendar press starts a session draft on a card or a home copy. A play-now post never plans a session, and
        without a flow nothing happens."""
        if press.surface.kind == "play_now" or self._session_flow is None:
            return
        await self._session_flow.start(press)

    async def poll(self, press: Press) -> None:
        """A 🗳️ press starts a poll on a card or a home copy. A play-now post never starts one, and without a flow nothing
        happens."""
        if press.surface.kind == "play_now" or self._poll_flow is None:
            return
        await self._poll_flow.start(press)

    async def poll_reaction(self, poll_id: int, user_id: str, emoji: str, channel_id: str, message_id: str) -> None:
        """A 📅 or 🔁 on a poll message. Not a press: the poll flow checks the presser and removes the reaction. Without a
        flow nothing happens."""
        if self._poll_flow is None:
            return
        await self._poll_flow.on_poll_reaction(poll_id, user_id, emoji, channel_id, message_id)

    async def wake(self, press: Press) -> None:
        """A wake press on any surface (card, copy or play-now post) wakes the card (AC4.8)."""
        if self._wake is None:
            return
        await self._wake.press(press.card_id, press.user_id)

    async def follow(self, press: Press) -> None:
        """A bell press. The core decides the role and its community (`usecases/follow.py`), and
        `follow_roles.toggle_follow` makes the change with its allowlist and hierarchy checks, under the card's lock. The
        replies are the adapter's."""
        card = await self._db.run(lambda c: cards.get_by_id(c, press.card_id))
        if card is None or card.state != "live":
            return
        guild = await self._games_guild.get()
        resolved = await self._db.run(lambda c: scope.resolve_scope(c, card, press.surface, guild))
        sub_id = None if resolved is scope.ELSEWHERE else resolved.sub_id
        async with self._locks.get(card.id):
            outcome = await uc_follow.toggle_follow(self._follow_intent_deps, actor=ActorRef(CHAT_NAME, press.user_id),
                                                    card_id=card.id, scope=resolved)
            result = None
            if isinstance(outcome, Done):
                result = await follow_roles.toggle_follow(self._follow_deps, outcome.detail.place.id, press.user_id,
                                                          card, member_role_ids=press.member_role_ids, sub_id=sub_id)
        if isinstance(outcome, Refused):
            await self._follow_refused(press, card, resolved, outcome.reason, guild)
            return
        await self._follow_reply(press.user_id, card, result, sub_id=sub_id)

    async def _follow_refused(self, press: Press, card: Card, resolved: scope.Scope | scope.Elsewhere,
                              reason: str, guild: str | None) -> None:
        """What a refused bell press says. A copy's bell with no role or no community does nothing, and nothing is said.
        A card's own bell with no role or no community is told it is unavailable, as before."""
        if reason == "elsewhere":
            await self._follow_elsewhere(press.user_id, card, guild)
            return
        if reason == "not_live":
            return
        if resolved is not scope.ELSEWHERE and resolved.sub is not None:
            log_event(log, "press_ignored", card_id=card.id, sub_id=resolved.sub_id, reason="no_role")
            return
        if reason == "no_guild":   # no games community to toggle in: nothing is changed
            await self._dm_presser(press.user_id, text.FOLLOW_UNAVAILABLE, card)
            return
        # A card with no stored follow role: the same refusal the role check gave before the core decided it.
        log_event(log, "follow_refused", card_id=card.id, sub_id=None, reason="not_allowlisted")
        await self._follow_reply(press.user_id, card, follow_roles.ToggleResult(Toggle.UNAVAILABLE, "not_allowlisted"),
                                 sub_id=None)

    async def _follow_reply(self, user_id: str, card: Card, result: follow_roles.ToggleResult,
                            *, sub_id: int | None) -> None:
        if result.outcome is Toggle.ADDED:
            await self._dm_presser(user_id, text.FOLLOW_ADDED, card)
        elif result.outcome is Toggle.REMOVED:
            await self._dm_presser(user_id, text.FOLLOW_REMOVED, card)
        else:
            await self._dm_presser(user_id, text.FOLLOW_UNAVAILABLE, card)
            # A card with no follow role was cleared on purpose: the press is unavailable, and nothing is wrong to report.
            cleared = result.reason == "not_allowlisted" and card.follow_role is None and sub_id is None
            if result.reason is not None and result.reason != "no_bot_id" and not cleared:
                await self._alert_admins_once(card, result.reason, sub_id)

    async def _follow_elsewhere(self, user_id: str, card: Card, guild: str | None) -> None:
        """A copy outside the games community: no role call, only a DM that points at the card in the games channel."""
        title = render.escape(card.title)
        posted = await self._db.run(lambda c: bindings.card_message(c, card.id))
        if self._config.instance_url and guild and posted is not None:
            link = render.jump_link(text.JUMP_LABEL_CARD, self._config.instance_url, guild, posted.channel_id,
                                    posted.message_id)
            content = text.FOLLOW_ELSEWHERE.format(card=title, link=link)
        else:
            content = text.FOLLOW_ELSEWHERE_NO_LINK.format(card=title)
        await notify.dm_user(self._rest, user_id, content, backoff=self._backoff)

    async def _dm_presser(self, user_id: str, template: str, card: Card) -> None:
        await notify.dm_user(self._rest, user_id, template.format(card=render.escape(card.title)),
                             backoff=self._backoff)

    async def _alert_admins_once(self, card: Card, reason: str, sub_id: int | None) -> None:
        """One admin DM per card, subscription and reason, so a scope's failure never hides the home alert or the
        reverse. The mark is set before the send, so a failed DM is not retried by a press."""
        key = (card.id, sub_id, reason)
        if key in self._follow_alerted:
            return
        self._follow_alerted.add(key)
        content = text.FOLLOW_ADMIN_ALERT.format(slug=card.slug, reason=text.FOLLOW_REASON[reason])
        await notify.dm_admins(self._rest, self._config, content, failed_event="admin_alert_failed")

    async def play_now(self, press: Press) -> None:
        card = await self._db.run(lambda c: cards.get_by_id(c, press.card_id))
        if card is None or card.state != "live":
            return
        # A far play-now post has no scope and is refused as before. A far copy resolves to its subscription's scope in
        # local or both mode, and to ELSEWHERE when it is a redirect copy.
        if press.surface.sub_id is None and not press.surface.home_community:
            await notify.dm_user(self._rest, press.user_id, text.PLAY_NOW_ELSEWHERE, backoff=self._backoff)
            return
        games_guild = await self._games_guild.get()
        resolved = await self._db.run(lambda c: scope.resolve_scope(c, card, press.surface, games_guild))
        if resolved is scope.ELSEWHERE:
            await notify.dm_user(self._rest, press.user_id, text.PLAY_NOW_ELSEWHERE, backoff=self._backoff)
            return
        targets = await self._play_now_targets(press, card, resolved)
        if targets is None:
            return
        status = self._status_of(card.id)
        home_channel = scope.scope_target(card, self._config, scope.home_scope(card, None))
        # AC3.7: only a home call is mirrored. A subscription's own call stays in its channel.
        calls = [uc_play_now.PlayNowTarget(
                     place=PlaceRef(CHAT_NAME, channel_id), community=PlaceRef(CHAT_NAME, guild_id),
                     mirrored=resolved.sub_id is None and channel_id == home_channel)
                 for channel_id, guild_id in targets]
        chat = _PlayNowPress(self, card)
        deps = uc_play_now.PlayNowDeps(db=self._db, clock=self._clock, chat=chat,
                                       cooldown_seconds=self._config.play_now_cooldown_seconds,
                                       expiry_seconds=self._config.play_now_expiry_seconds)
        # The cooldown check and the posts share the card's lock, so two presses cannot both post (AC4.7). The core
        # runs both under it. A home call's mirrors are posted under the lock with their row, and seeded after it.
        async with self._locks.get(card.id):
            outcome = await uc_play_now.press_play_now(deps, actor=ActorRef(CHAT_NAME, press.user_id), card=card,
                                                       scope=resolved, status=status, targets=calls)
            cooling = None
            if isinstance(outcome, Refused) and outcome.reason == "cooling":
                cooling = await self._db.run(lambda c: play_now.latest_for_scope(c, card.id, resolved.sub_id))
        if cooling is not None:
            await self._dm_cooldown(press.user_id, card, cooling)
            return
        if isinstance(outcome, Refused):
            await self._press_failed(press, card, chat.failures)
            return
        wanted = [PLAY_NOW_EMOJI] + ([WAKE_EMOJI] if chat.offers_wake else [])
        for channel_id, message_id in chat.posted + chat.mirror_posted:
            await self._seeder.seed(channel_id, message_id, wanted, card_id=card.id)   # outside the card lock
            log_event(log, "play_now_posted", card_id=card.id, channel_id=channel_id)

    def _log_target_failure(self, card_id: int, channel_id: str, exc: Exception) -> None:
        """Logs one target's failed send with ids and status or reason only. The other target is not affected."""
        if isinstance(exc, GamesChannelRefused):
            log_event(log, "play_now_refused", level=logging.WARNING, card_id=card_id, reason="games_channel")
        else:
            log_event(log, "play_now_failed", level=logging.WARNING, card_id=card_id, channel_id=channel_id,
                      **_failure_fields(exc))

    async def _press_failed(self, press: Press, card: Card, failures: list[Exception]) -> None:
        """A press that posted nothing. A refusal is silent, a failed send is told by DM, and any other failure is raised
        as it was before there were two targets."""
        if any(isinstance(exc, FluxerHTTPError) for exc in failures):
            await self._dm_presser(press.user_id, text.PLAY_NOW_UNAVAILABLE, card)
            return
        for exc in failures:
            if not isinstance(exc, GamesChannelRefused):
                raise exc

    async def _play_now_targets(self, press: Press, card: Card,
                                resolved: scope.Scope) -> list[tuple[str, str]] | None:
        """The (channel id, community id) pairs a press posts to, or None after the presser has been told why not.
        A subscription scope posts once, in its own target (scope.checked_target), and never at home.
        A press on the card posts once, in the card's target: its verified play-now channel, else PLAY_NOW_CHANNEL_ID.
        A press on a home copy posts in the copy's channel, and also in the card's target when that is another channel."""
        if resolved.sub is not None:
            target, reason = await scope.checked_target(self._rest, self._config, card, resolved)
            if target is None:
                template = text.PLAY_NOW_NO_CHANNEL if reason == "no_channel" else text.PLAY_NOW_UNAVAILABLE
                await self._dm_presser(press.user_id, template, card)
                return None
            return [target]
        if press.surface.kind == "copy" and press.surface.guild_id is not None:
            copy_target = (press.surface.channel_id, press.surface.guild_id)
            # The target is looked up before the cooldown check, by design: a cooled-down copy press still costs one
            # channel lookup. Moving the lookup under the card lock would hold the lock across a REST call.
            home_target, _ = await self._home_target(card)
            if home_target is None or home_target[0] == copy_target[0]:
                return [copy_target]
            return [copy_target, home_target]
        home_target, reason = await self._home_target(card)
        if home_target is None:
            template = text.PLAY_NOW_NO_CHANNEL if reason == "no_channel" else text.PLAY_NOW_UNAVAILABLE
            await self._dm_presser(press.user_id, template, card)
            return None
        return [home_target]

    async def _home_target(self, card: Card) -> tuple[tuple[str, str] | None, str | None]:
        """The play-now target of the card's home scope (scope.checked_target), logged as a play-now failure."""
        return await scope.checked_target(self._rest, self._config, card, scope.home_scope(card, None))

    async def _send_and_store(self, card: Card, view: PlayNowCall, scope_sub_id: int | None) -> tuple[str, int]:
        """Sends the play-now message the core showed and stores its row in the scope. Runs under the card's lock. Returns
        the new message's id and the new row's id. The message mentions only the view's `mention_role`."""
        role_id = None if view.mention_role is None else view.mention_role.id
        channel_id = view.target.id
        payload = render.play_now_message(card, role_id=role_id, playing=view.playing_count, ended=False,
                                          instance_url=self._config.instance_url)
        sent = await self.send_play_now(channel_id, payload, role_id)
        message_id = str(sent["id"])
        try:
            row_id = await self._db.run(lambda c: _store_play_now(c, card, view, channel_id, message_id, scope_sub_id))
        except Exception:
            # With no row the message would never expire, so it is deleted; the press then fails as any other press does.
            log_event(log, "play_now_store_failed", level=logging.WARNING, card_id=card.id)
            await self._discard_unstored(channel_id, message_id, card.id)
            raise
        return message_id, row_id

    async def _post_mirrors(self, card: Card, row_id: int) -> list[tuple[str, str]]:
        """Posts the new home call into each both copy's channel, under the card's lock. Each mirror mentions only its
        subscription's own role, or nobody. Returns the (channel, message) pairs posted, for seeding after the lock. A
        failed mirror is logged and the home call is unaffected."""
        targets = await self._db.run(lambda c: self._mirror_targets(c, card))
        posted: list[tuple[str, str]] = []
        for sub, channel_id, role_id in targets:
            payload = render.play_now_message(card, role_id=role_id, playing=1, ended=False,
                                              instance_url=self._config.instance_url, far=True)
            try:
                message_id = await self._mirror_post.sync(sub=sub, channel_id=channel_id, kind="play_now",
                                                          object_id=row_id, payload=payload,
                                                          allowed_mentions=play_now_mentions(role_id))
            except Exception as exc:  # noqa: BLE001 - a failed mirror is logged; the home call stands
                log_event(log, "play_now_mirror_failed", level=logging.WARNING, card_id=card.id, sub_id=sub.id,
                          **_failure_fields(exc))
                continue
            if message_id is not None:
                posted.append((channel_id, message_id))
        return posted

    def _mirror_targets(self, conn: Any, card: Card) -> list[tuple[subscriptions.Subscription, str, str | None]]:
        """Each active both copy with its mirror channel and its own follow role (None when it has none in its own
        community)."""
        found: list[tuple[subscriptions.Subscription, str, str | None]] = []
        for sub, channel_id in self._mirror_post.targets(conn, card):
            role = _scope_role_in(scope.scope_for_sub(conn, card, sub), sub.guild_id)
            found.append((sub, channel_id, role))
        return found

    async def _mirror_rows(self, play_now_id: int) -> list[mirrors.Mirror]:
        """The stored mirrors of one play-now call, in subscription order."""
        return await self._db.run(lambda c: mirrors.for_object(c, "play_now", play_now_id))

    async def _mirror_role(self, card: Card, sub_id: int) -> str | None:
        """The follow role a mirror of this subscription shows: its stored role, when it is in the subscription's own
        community. None when the subscription is gone."""
        def read(conn: Any) -> str | None:
            sub = subscriptions.get_by_id(conn, sub_id)
            return None if sub is None else _scope_role_in(scope.scope_for_sub(conn, card, sub), sub.guild_id)

        return await self._db.run(read)

    async def _sync_play_now_mirrors(self, card: Card, pn: play_now.PlayNow, *, playing: int | None,
                                     ended: bool) -> None:
        """Edits every stored mirror of a play-now call to the count and state of the home message. It edits only: a
        mirror is posted when its call is stored, never by a count. Runs under the card's lock and reads no reactors.
        Each edit that fails is logged by the mirror layer, and the other mirrors still run."""
        for row in await self._mirror_rows(pn.id):
            role_id = None if ended else await self._mirror_role(card, row.sub_id)
            payload = render.play_now_message(card, role_id=role_id, playing=playing, ended=ended,
                                              instance_url=self._config.instance_url, far=True)
            try:
                await self._mirror_post.edit_stored(row, payload)
            except Exception as exc:  # noqa: BLE001 - one mirror's failed edit must not stop the others
                log_event(log, "play_now_mirror_failed", level=logging.WARNING, card_id=card.id, sub_id=row.sub_id,
                          **_failure_fields(exc))

    async def _discard_unstored(self, channel_id: str, message_id: str, card_id: int) -> None:
        """Deletes a play-now message whose row could not be stored. Its reactions and buttons would otherwise stay up
        on a message that nothing ever ends."""
        try:
            await self._rest.delete_message(channel_id, message_id)
        except Exception as exc:  # noqa: BLE001 - a failed delete is logged; the press is still told it failed
            log_event(log, "play_now_discard_failed", level=logging.WARNING, card_id=card_id, **_failure_fields(exc))

    async def send_play_now(self, channel_id: str, payload: dict[str, Any], role_id: str | None) -> dict[str, Any]:
        """The one send of a play-now message. A send aimed at the games channel is refused before the REST call."""
        if channel_id == self._config.games_channel_id:
            raise GamesChannelRefused
        return await self._rest.send_message(channel_id, content=payload["content"], embeds=payload["embeds"],
                                             allowed_mentions=play_now_mentions(role_id))

    async def _dm_cooldown(self, user_id: str, card: Card, last: play_now.PlayNow) -> None:
        title = render.escape(card.title)
        message_id = await self._db.run(lambda c: bindings.play_now_message(c, last.id))
        if self._config.instance_url is None or message_id is None:
            content = text.PLAY_NOW_COOLDOWN_NO_LINK.format(card=title)
        else:
            link = render.jump_link(text.JUMP_LABEL_MESSAGE, self._config.instance_url, last.guild_id,
                                    last.channel_id, message_id)
            content = text.PLAY_NOW_COOLDOWN.format(card=title, link=link)
        await notify.dm_user(self._rest, user_id, content, backoff=self._backoff)

    async def me_too_changed(self, card_id: int, surface: Surface, user_id: str) -> None:
        """A play-now reaction (PLAY_NOW_EMOJI) was added or removed on a live play-now message: the message's count is
        recounted and edited (AC4.9).
        The reactor pages are read outside the card lock, so a 429 retry never stalls the card. An edit never re-pings.
        Each recount takes a ticket before it reads, and an edit is skipped when a newer recount's count is already on the
        message. Overlapping recounts can therefore finish in any order, and the newest count still stands.
        `user_id` is not needed: the count is read from the message, not from the event."""
        # A mirror's press counts toward its home call: the home message id is the one the call is keyed by.
        pn = await self._db.run(lambda c: bindings.live_play_now_for_message(c, surface.mirror_of or surface.message_id))
        if pn is None:
            return   # ended (AC4.10), or not a play-now message
        message_id = await self._db.run(lambda c: bindings.play_now_message(c, pn.id))
        if message_id is None:
            return   # a stored post with no message cannot be read or edited
        ticket = next(self._recount_tickets)
        try:
            count = await self._count_playing(pn)
        except Exception as exc:  # noqa: BLE001 - a failed count leaves the message as it is
            log_event(log, "play_now_count_failed", level=logging.WARNING, card_id=card_id,
                      **_failure_fields(exc))
            return
        async with self._locks.get(card_id):
            live = await self._db.run(lambda c: bindings.live_play_now_for_message(c, message_id))
            card = await self._db.run(lambda c: cards.get_by_id(c, card_id))
            if live is None or card is None:
                return
            if ticket < self._recount_applied.get(message_id, 0):
                return   # a newer recount has already been shown: this older count must not replace it
            try:
                await self._edit_play_now(card, pn, playing=count, ended=False)
            except Exception as exc:  # noqa: BLE001 - a failed edit leaves the message as it is, and is logged
                log_event(log, "play_now_edit_failed", level=logging.WARNING, card_id=card_id, **_failure_fields(exc))
                return
            self._recount_applied[message_id] = ticket
            await self._sync_play_now_mirrors(card, pn, playing=count, ended=False)
        log_event(log, "play_now_count", card_id=card_id, count=count)

    async def _count_playing(self, pn: play_now.PlayNow) -> int:
        """The people on the call's play-now reaction, across the home message and every stored mirror: the distinct
        non-bot reactors plus the presser, counted once. The home message's read must succeed. A mirror whose read fails
        is logged and left out, so the count is then a floor. Each page waits for the channel's budget. The reactor ids
        are read here and kept nowhere: not stored, not logged."""
        reactors: set[str] = set()
        message_id = await self._db.run(lambda c: bindings.play_now_message(c, pn.id))
        if message_id is None:
            raise LookupError("play_now_unbound")
        await self._read_reactors(pn.card_id, pn.channel_id, message_id, reactors)
        for row in await self._mirror_rows(pn.id):
            try:
                await self._read_reactors(pn.card_id, row.channel_id, row.message_id, reactors)
            except Exception as exc:  # noqa: BLE001 - a mirror that cannot be read is left out of the count
                log_event(log, "play_now_count_failed", level=logging.WARNING, card_id=pn.card_id,
                          **_failure_fields(exc))
        return len(reactors | {pn.presser_id})

    async def _read_reactors(self, card_id: int, channel_id: str, message_id: str, reactors: set[str]) -> None:
        """Adds one message's non-bot play-now reactors to `reactors`. Pages follow `has_more` and `next_after` (the
        last id when `next_after` is absent). The read stops at the last page, when a page adds no new user, when the
        cursor does not advance, or after MAX_REACTOR_PAGES pages. The last two are logged, and a capped read is a
        floor."""
        seen: set[str] = set()
        after: str | None = None
        for _ in range(MAX_REACTOR_PAGES):
            await self._pacer.wait(channel_id)
            page = await self._rest.get_reaction_users_page(channel_id, message_id, PLAY_NOW_EMOJI,
                                                            limit=REACTOR_PAGE, after=after)
            before = len(seen)
            for user in page.users:
                seen.add(user["id"])
                if user.get("bot") is not True and user["id"] != self._identity.user_id:
                    reactors.add(user["id"])
            if not page.has_more:
                return
            cursor = page.next_after or (page.users[-1]["id"] if page.users else None)
            if cursor is None or cursor == after or len(seen) == before:
                log_event(log, "play_now_count_stalled", level=logging.WARNING, card_id=card_id)
                return
            after = cursor
        log_event(log, "play_now_count_truncated", level=logging.WARNING, card_id=card_id)

    async def _count_for_end(self, pn: play_now.PlayNow) -> int | None:
        """The count an ended message shows, or None when it cannot be read: the count line is then left out."""
        try:
            return await self._count_playing(pn)
        except Exception as exc:  # noqa: BLE001 - a failed recount omits the count rather than showing a guess
            log_event(log, "play_now_count_failed", level=logging.WARNING, card_id=pn.card_id,
                      **_failure_fields(exc))
            return None

    async def expire_play_now(self) -> None:
        """Ends each play-now message whose expiry has passed (AC4.10). The core decides which rows expire and holds each
        row's card lock around its update. The reactor counts are read here, before the lock, and the reaction clears
        run after it. A failure on one message is logged, and the other due messages still end."""
        await uc_play_now.expire_play_now(self._end_deps)

    @property
    def end_deps(self) -> uc_play_now.PlayNowEndDeps:
        """The core's play-now expiry bundle, for a core plan that ends a scope's or a card's posts."""
        return self._end_deps

    async def count_play_now(self, rows: Iterable[play_now.PlayNow]) -> dict[int, int]:
        """The reactor counts that ended messages will show, keyed by play-now id. Call before taking the card lock. A
        row whose count cannot be read has no entry, and its ended message leaves the count line out."""
        counts: dict[int, int] = {}
        for pn in rows:
            playing = await self._count_for_end(pn)
            if playing is not None:
                counts[pn.id] = playing
        return counts

    async def end_play_now_locked(self, rows: Iterable[play_now.PlayNow],
                                  counts: Mapping[int, int]) -> list[play_now.PlayNow]:
        """Expires each row that is still live and edits its message to the ended wording, with the count from `counts`
        (no REST read here, so it is safe under the lock). Returns the rows this call expired: their reactions are
        removed by clear_reactions after the lock is released, for the targets reaction_targets gives them. The caller
        holds the card's lock. The core decides the expiry; the edit comes back through `_PlayNowEnds`."""
        return await uc_play_now.end_play_now_locked(self._end_deps, rows, counts)

    async def reaction_targets(self, rows: Iterable[play_now.PlayNow]) -> list[tuple[str, str]]:
        """The (channel, message) pairs whose reactions an ended play-now post leaves: its own message and each stored
        mirror of it. It reads the database only, so it is safe under the card's lock. Call it before the mirror rows
        are deleted, because a mirror whose row is gone can no longer be named."""
        targets: list[tuple[str, str]] = []
        posts = list(rows)
        homes = await self._db.run(lambda c: bindings.play_now_messages(c, [pn.id for pn in posts]))
        for pn in posts:
            if pn.id in homes:
                targets.append((pn.channel_id, homes[pn.id]))
            targets.extend((row.channel_id, row.message_id) for row in await self._mirror_rows(pn.id))
        return targets

    async def clear_reactions(self, targets: Iterable[tuple[str, str]]) -> None:
        """Removes every reaction from each (channel, message) of `targets`. Call after the card's lock is released."""
        for channel_id, message_id in targets:
            await self._remove_reactions_at(channel_id, message_id)

    async def _show_ended(self, view: PlayNowCall) -> None:
        """Edits an expired call's home message and its mirrors to the ended wording, from the core's expired view. The
        row is already expired, so it is read by id. Runs under the card's lock."""
        pn = await self._db.run(lambda c: play_now.get_by_id(c, view.play_now_id))
        if pn is None:
            return
        home = await self._db.run(lambda c: bindings.play_now_message(c, pn.id))
        if home is not None:
            self._recount_applied.pop(home, None)   # an ended message keeps no recount ticket
        try:
            await self._edit_play_now(view.card, pn, playing=view.playing_count, ended=True)
        except Exception as exc:  # noqa: BLE001 - a failed edit is logged; the reactions are removed all the same
            log_event(log, "play_now_end_failed", level=logging.WARNING, card_id=pn.card_id, channel_id=pn.channel_id,
                      **_failure_fields(exc))
        await self._sync_play_now_mirrors(view.card, pn, playing=view.playing_count, ended=True)

    async def _remove_reactions_at(self, channel_id: str, message_id: str) -> None:
        await self._pacer.wait(channel_id)
        try:
            await self._rest.remove_all_reactions(channel_id, message_id)
        except FluxerHTTPError as exc:
            if exc.status == 404:   # the message is already gone, so it has no reactions left to remove
                return
            log_event(log, "play_now_reactions_not_removed", level=logging.WARNING, channel_id=channel_id,
                      status=exc.status)
        except Exception as exc:  # noqa: BLE001 - one message's failed removal must not stop the others
            log_event(log, "play_now_reactions_not_removed", level=logging.WARNING, channel_id=channel_id,
                      reason=type(exc).__name__)

    async def _edit_play_now(self, card: Card, pn: play_now.PlayNow, *, playing: int | None, ended: bool) -> None:
        """Rewrites the message from the card's current render. The edit allows no mention, so it never re-pings. The
        role named in the render is the row's own scope's role, never another scope's."""
        message_id = await self._db.run(lambda c: bindings.play_now_message(c, pn.id))
        if message_id is None:
            return   # a post with no message has nothing to edit
        role_id = None if ended else await self._row_role_in(card, pn)
        payload = render.play_now_message(card, role_id=role_id, playing=playing, ended=ended,
                                          instance_url=self._config.instance_url)
        await self._rest.edit_message(pn.channel_id, message_id, content=payload["content"],
                                      embeds=payload["embeds"], allowed_mentions={"parse": []})

    async def _row_role_in(self, card: Card, pn: play_now.PlayNow) -> str | None:
        """The follow role of the play-now row's scope, when it belongs to the row's community. A home row uses the
        card's follow role. A subscription row whose subscription is gone has no role."""
        def tx(conn: Any) -> scope.Scope | None:
            if pn.scope_sub_id is None:
                return scope.home_scope(card, None)
            sub = subscriptions.get_by_id(conn, pn.scope_sub_id)
            return None if sub is None else scope.scope_for_sub(conn, card, sub)

        row_scope = await self._db.run(tx)
        return None if row_scope is None else _scope_role_in(row_scope, pn.guild_id)

    async def rsvp_changed(self, session_id: int, user_id: str, choice: rsvp.Choice, added: bool, *,
                           via_sub_id: int | None = None, message_id: str | None = None) -> None:
        """An RSVP reaction was added or removed on a session message, the home message or a mirror (`via_sub_id` is the
        mirror's subscription, None for home; `message_id` is the message the reaction came from). The presence row and
        the states change in one transaction under the card's lock, and only while the session is upcoming (AC4.10). The
        message is then edited, and each promoted user is DMed. A removal is rechecked before the lock: while the user
        still holds the emoji on another message of the session, the removal is ignored and their origin moves to the
        holder. A failed recheck keeps the RSVP. RSVPs bypass the kill switch and the rate limits, and never kick the
        poller: the card's count updates on its next scheduled tick. `user_id` is stored and never logged."""
        if self._session_deps is None:
            return
        found = await self._db.run(lambda c: sessions.get(c, session_id))
        if found is None:
            return
        holds = None if added else await self._remove_recheck(found, user_id, choice, message_id)
        if not added and holds is None:
            return                                            # the recheck could not read: keep the RSVP
        # A removal that another message still holds is ignored, and only the origin moves (set_rsvp's holder).
        holder = Holder(holds.origin) if holds is not None and holds.elsewhere else None
        await uc.set_rsvp(self._session_deps, actor=notify.actor_of(user_id), session_id=session_id, choice=choice,
                          present=added, via_sub_id=via_sub_id, holder=holder)

    async def _remove_recheck(self, session: Session, user_id: str, choice: rsvp.Choice,
                              message_id: str | None) -> _Holds | None:
        """Whether the user still holds this RSVP emoji on another message of the session: the home message or a mirror,
        other than `message_id`, the message the removal came from. Only this one emoji is read, and nothing is read under
        the card lock. None when a read fails, so the caller keeps the RSVP. Logs the reason key only."""
        emoji = _EMOJI_FOR[choice]
        mirror_rows = await self._db.run(lambda c: mirrors.for_object(c, "session", session.id))
        try:
            home_message = await self._db.run(lambda c: bindings.session_message(c, session.id))
            home = (home_message is not None and home_message != message_id
                    and user_id in await self._reactor_ids(session.channel_id, home_message, emoji))
        except _ReactorsUnreadable as exc:
            log_event(log, "rsvp_recheck_failed", level=logging.WARNING, session_id=session.id, **exc.fields)
            return None
        subs: list[int] = []
        for row in sorted(mirror_rows, key=lambda r: r.sub_id):
            if row.message_id == message_id:
                continue
            try:
                holds = user_id in await self._reactor_ids(row.channel_id, row.message_id, emoji)
            except _ReactorsUnreadable as exc:
                if await self._mirror_holds_nothing(row, exc):
                    continue
                log_event(log, "rsvp_recheck_failed", level=logging.WARNING, session_id=session.id, **exc.fields)
                return None
            if holds:
                subs.append(row.sub_id)
        return _Holds(home_holds=home, mirror_subs=tuple(subs))

    async def _edit_session_coalesced(self, session: Session, ticket: int) -> None:
        """Edits the session message unless a newer RSVP change has already committed: that change's edit renders after
        this one and covers it. The ticket check only skips redundant edits. `edit_session` re-reads the session, its card
        and the counts under the edit lock, so the last PATCH always shows the newest state, a cancel included. It edits
        only the session's stored channel (AC10.3)."""
        if self._session_post is None or not self._tickets.is_latest(session.id, ticket):
            return
        try:
            await self._session_post.edit_session(session.id)
        except Exception as exc:  # noqa: BLE001 - a failed count edit is logged; the next change edits again
            log_event(log, "session_edit_failed", level=logging.WARNING, session_id=session.id,
                      **_failure_fields(exc))

    async def reconcile_sessions(self) -> None:
        """At startup, each upcoming session's stored RSVP rows are corrected from the reactions on its message, then
        recomputed. The reactor lists are read under the card lock, so a live RSVP change either lands before the reads
        or waits until the reconcile has committed. A session whose lists cannot all be read is skipped whole, so a
        partial read never deletes a row. An edit and the promotion DMs follow only when a row changed. A session that
        raises is logged, and the sessions after it are still reconciled. There is no kick: the poller's first tick
        follows its reconcile anyway."""
        if self._session_post is None:
            return
        upcoming = await self._db.run(sessions.all_upcoming)
        for listed in upcoming:
            try:
                await self._reconcile_session(listed)
            except Exception as exc:  # noqa: BLE001 - one session's failure must not stop the sessions after it
                log_event(log, "session_reconcile_failed", level=logging.WARNING, session_id=listed.id,
                          **_failure_fields(exc))

    async def _reconcile_session(self, listed: Session) -> None:
        try:
            # Before the card lock, as no reactor read is under it.
            mirror_readings = await self._read_mirror_reactions(listed)
        except _ReactorsUnreadable as exc:
            log_event(log, "session_reconcile_skipped", level=logging.WARNING, session_id=listed.id, **exc.fields)
            return
        async with self._locks.get(listed.card_id):
            try:
                home = await self._read_reactions(listed)
            except _ReactorsUnreadable as exc:
                log_event(log, "session_reconcile_skipped", level=logging.WARNING, session_id=listed.id, **exc.fields)
                return
            readings, via = _merge_readings(home, mirror_readings)
            readable = frozenset(sub_id for sub_id, _per_choice in mirror_readings)
            now = int(self._clock())

            def tx(c: Any) -> tuple[Session, Card, rsvp.Outcome | None] | None:
                s = sessions.get(c, listed.id)
                if s is None or s.state != "upcoming":
                    return None                                   # only upcoming sessions are repaired
                card = cards.get_by_id(c, s.card_id)
                if card is None:
                    return None
                carried_readings, carried_via, kept = _carry_unreadable(c, s.id, readings, via, readable)
                changed = sessions.reconcile_presence(c, s, carried_readings, now, via=carried_via, kept=kept)
                if carried_via is not None:
                    session_presence.after_reconcile(c, s.id, carried_via, kept)
                if not changed:
                    return s, card, None
                return s, card, sessions.recompute(c, s, sessions.effective_seats(s, card), now)

            result = await self._db.run(tx)
            if result is None:
                return
            session, card, outcome = result
            ticket = 0   # the real tickets start at 1, so 0 never matches a newer change
            if outcome is not None:
                ticket = self._tickets.stamp(session.id)
        log_event(log, "session_reconciled", session_id=session.id, card_id=session.card_id,
                  outcome="changed" if outcome is not None else "unchanged")
        if outcome is None:
            return
        await self._edit_session_coalesced(session, ticket)
        await self._session_post.dm_promoted(session, card, outcome.promoted)

    async def _read_reactions(self, listed: Session) -> dict[rsvp.Choice, set[str]]:
        """The reactors on each RSVP reaction of the session's home message. Raises _ReactorsUnreadable if any list is not
        read in full, so the caller can leave every row alone. A session with no home message binding has nothing to read
        (it was stored but not shown), so it is skipped rather than read as empty."""
        message_id = await self._db.run(lambda c: bindings.session_message(c, listed.id))
        if message_id is None:
            raise _ReactorsUnreadable({"reason": "reactors_no_message"})
        return await self._read_message_reactions(listed.channel_id, message_id)

    async def _read_message_reactions(self, channel_id: str, message_id: str) -> dict[rsvp.Choice, set[str]]:
        readings: dict[rsvp.Choice, set[str]] = {}
        for emoji, choice in _RSVP_READINGS:
            readings[choice] = await self._reactor_ids(channel_id, message_id, emoji)
        return readings

    async def _read_mirror_reactions(self, listed: Session) -> list[tuple[int, dict[rsvp.Choice, set[str]]]]:
        """The RSVP reactors on each readable mirror of the session, as (subscription id, readings). A mirror that
        answers 404 is dropped, and one that answers 403 is left out, so neither skips the session. A mirror left out
        here is unreadable to the reconcile, and its origin's real rows are carried (`_carry_unreadable`). Any other
        failure raises _ReactorsUnreadable, and the whole session is skipped, as for the home message."""
        rows = await self._db.run(lambda c: mirrors.for_object(c, "session", listed.id))
        readings: list[tuple[int, dict[rsvp.Choice, set[str]]]] = []
        for row in sorted(rows, key=lambda r: r.sub_id):
            try:
                per_choice = await self._read_message_reactions(row.channel_id, row.message_id)
            except _ReactorsUnreadable as exc:
                if await self._mirror_holds_nothing(row, exc):
                    continue
                raise
            readings.append((row.sub_id, per_choice))
        return readings

    async def _mirror_holds_nothing(self, row: mirrors.Mirror, exc: _ReactorsUnreadable) -> bool:
        """Whether an unreadable mirror is treated as holding no reaction. A 404 means its message is gone, so its row
        is dropped (as MirrorPost drops one on a 404 edit). A 403 keeps the row and is logged: the bot cannot read it.
        Any other failure is not known to hold nothing, so it returns False and the caller keeps the RSVP or skips."""
        if exc.status == 404:
            await self._db.run(lambda c: mirrors.delete_if(c, row.id, row.message_id))
            log_event(log, "mirror_dropped", level=logging.INFO, sub_id=row.sub_id, mirror_id=row.id, kind=row.kind,
                      status=404)
            return True
        if exc.status == 403:
            log_event(log, "mirror_unreadable", level=logging.WARNING, sub_id=row.sub_id, mirror_id=row.id,
                      kind=row.kind, reason="forbidden")
            return True
        return False

    async def _reactor_ids(self, channel_id: str, message_id: str, emoji: str) -> set[str]:
        """The non-bot users on one reaction of a message, paged the way `_count_playing` pages them: each page waits for
        the channel's budget, pages follow `has_more` and `next_after`, and the bot's own id is skipped. Raises
        _ReactorsUnreadable, with the reason for the skip log, when a page fails, an item is not a user with a snowflake
        id, the paging stalls, or it runs past MAX_REACTOR_PAGES, so the caller leaves the rows alone."""
        reactors: set[str] = set()
        seen: set[str] = set()
        after: str | None = None
        for _ in range(MAX_REACTOR_PAGES):
            await self._pacer.wait(channel_id)
            try:
                page = await self._rest.get_reaction_users_page(channel_id, message_id, emoji,
                                                                limit=REACTOR_PAGE, after=after)
            except Exception as exc:  # noqa: BLE001 - a failed page skips this session; the caller logs why
                raise _ReactorsUnreadable(_failure_fields(exc)) from None
            if any(not isinstance(user, dict) or not is_snowflake(user.get("id")) for user in page.users):
                raise _ReactorsUnreadable({"reason": "reactors_malformed"})
            before = len(seen)
            for user in page.users:
                seen.add(user["id"])
                if user.get("bot") is not True and user["id"] != self._identity.user_id:
                    reactors.add(user["id"])
            if not page.has_more:
                return reactors
            cursor = page.next_after or (page.users[-1]["id"] if page.users else None)
            if cursor is None or cursor == after or len(seen) == before:
                raise _ReactorsUnreadable({"reason": "reactors_stalled"})
            after = cursor
        raise _ReactorsUnreadable({"reason": "reactors_truncated"})


def _carry_unreadable(conn: Any, session_id: int, readings: dict[rsvp.Choice, set[str]], via: dict[str, int | None],
                      readable: frozenset[int]
                      ) -> tuple[dict[rsvp.Choice, set[str]], dict[str, int | None], frozenset[tuple[str, str]]]:
    """The readings, origins and kept rows for the startup reconcile, with the real RSVPs whose origin mirror cannot be
    read carried over. An origin is unreadable when its mirror answers 403, when its mirror answered 404 and was
    dropped, or when the session has no stored mirror of that subscription any more (the copy left both, or was
    unsubscribed). A row is carried too when its origin's current mirror is not the message the row was seen on
    (`via_message_id`): that mirror was posted after the reaction, so it cannot show it.
    `readable` lists the origins whose mirror was read. A carried row stays as it is when no readable message shows that
    same choice for that user: the bot cannot tell that the user left it. A user a readable message shows keeps the
    origin that reading gives (home wins). Every other row is reconciled as read."""
    unreadable = sessions.origin_subs(conn, session_id) - readable
    held = sessions.presence_from_subs(conn, session_id, unreadable) + session_presence.predated_rows(conn, session_id)
    if not held:
        return readings, via, frozenset()
    carried: dict[rsvp.Choice, set[str]] = {choice: set(users) for choice, users in readings.items()}
    kept: set[tuple[str, str]] = set()
    for user_id, choice, _sub_id in held:
        if user_id in readings.get(choice, set()):
            continue
        carried.setdefault(choice, set()).add(user_id)
        kept.add((user_id, choice))
    return carried, dict(via), frozenset(kept)


def _merge_readings(home: dict[rsvp.Choice, set[str]],
                    mirror_readings: list[tuple[int, dict[rsvp.Choice, set[str]]]],
                    ) -> tuple[dict[rsvp.Choice, set[str]], dict[str, int | None]]:
    """The union of the home and mirror readings per choice, and each user's origin: None when the home message holds any
    RSVP of theirs (home wins), else the smallest mirror subscription they reacted through."""
    readings: dict[rsvp.Choice, set[str]] = {choice: set(users) for choice, users in home.items()}
    origin: dict[str, int] = {}
    for sub_id, per_choice in sorted(mirror_readings, key=lambda item: item[0]):
        for choice, users in per_choice.items():
            readings.setdefault(choice, set()).update(users)
            for user_id in users:
                origin.setdefault(user_id, sub_id)
    home_users = {user_id for users in home.values() for user_id in users}
    everyone = {user_id for users in readings.values() for user_id in users}
    via: dict[str, int | None] = {user_id: None if user_id in home_users else origin[user_id] for user_id in everyone}
    return readings, via


class _ReactorsUnreadable(Exception):
    """A reactor list that cannot be trusted, so its session is skipped whole. `fields` is the allowlisted reason for the
    skip log: the HTTP status, or the exception's type name, or a reactors_* reason key."""

    def __init__(self, fields: dict[str, Any]) -> None:
        super().__init__()
        self.fields = fields

    @property
    def status(self) -> object:
        """The HTTP status of the failed read, or None when the failure was not an HTTP answer."""
        return self.fields.get("status")
