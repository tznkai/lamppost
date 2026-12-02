# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The poll flow on Fluxer: 🗳️ starts a time poll for a card, typed DM replies vote in it, and 📅 or 🔁 on a closed poll's
message act on it.

The decisions are the core's (`lamppost.usecases.polls`). This module maps a press, a reaction or a DM reply onto them,
answers the reply in the DM it came from, and supplies what only Fluxer knows: the press's surface, the channel lookup,
the session publish for 📅 and the poll message's reaction removal. Each refusal is logged by the core as `poll_flow` (or
its poll action) with a reason, and names no user.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence

from fluxer_client.events import MessageCreate
from fluxer_client.rest import FluxerREST
from lamppost.domain import cards
from lamppost.domain.cards import Card
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.locks import CardLocks
from lamppost.domain import polls
from lamppost.logs import log_event
from lamppost.ports import ActorRef, Done
from lamppost.store.db import Database
from lamppost.usecases import polls as uc
from lamppost_fluxer import notify, render, scope, session_flow, text
from lamppost_fluxer.config import Config
from lamppost_fluxer.games import GamesGuild
from lamppost_fluxer.mirror_post import MirrorPost
from lamppost_fluxer.poll_deps import make_deps
from lamppost_fluxer.poll_post import PollPost
from lamppost_fluxer.presses import RUNOFF_EMOJI, SESSION_EMOJI, Press
from lamppost_fluxer import bindings

log = logging.getLogger(__name__)

MIN_RUNOFF_SECONDS = uc.MIN_RUNOFF_SECONDS   # re-exported for the callers that read the runoff rules from here
RUNOFF_CLOSE_MARGIN = uc.RUNOFF_CLOSE_MARGIN

_REFUSAL_TEXT = {"closed": text.POLL_REPLY_CLOSED, "not_recipient": text.POLL_NOT_RECIPIENT, "full": text.POLL_FULL}
_ACTION_BY_EMOJI = {SESSION_EMOJI: uc.SCHEDULE, RUNOFF_EMOJI: uc.RUNOFF}


def _refusal_text(refused: uc.VoteRefused) -> str:
    """The answer to a refused reply: the item's position and reason, then the format reminder for an item refusal."""
    if refused.index is None:
        return _REFUSAL_TEXT[refused.reason]
    reason_text = text.POLL_REPLY_REFUSED.get(refused.reason) or text.SESSION_TIME_REFUSED[refused.reason]
    return (text.POLL_REPLY_ITEM.format(index=refused.index, reason=reason_text) + "\n" + text.POLL_FORMAT + " "
            + text.SESSION_TIME_EXAMPLE)


class PollFlow:
    def __init__(self, *, db: Database, rest: FluxerREST, config: Config, locks: CardLocks, poll_post: PollPost,
                 backoff: DmBackoff, games_guild: GamesGuild, clock: Callable[[], float] = time.time,
                 kick: Callable[[], None] = lambda: None,
                 session_flow: session_flow.SessionFlow | None = None,
                 mirror_post: MirrorPost | None = None) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._locks = locks
        self._poll_post = poll_post
        self._backoff = backoff
        self._games_guild = games_guild
        self._clock = clock
        self._kick = kick
        self._session_flow = session_flow   # the session publish for 📅; without it 📅 on a poll does nothing
        self._mirror_post = mirror_post     # posts the poll mirrors of both copies; None leaves them out
        self._deps = make_deps(
            db=db, locks=locks, chat=poll_post, clock=clock, config=config, backoff=backoff, kick=kick,
            checked_target=self._checked_target,
            publish=self._publish if session_flow is not None else None)

    async def _checked_target(self, card: Card, resolved: scope.Scope) -> tuple[tuple[str, str] | None, str | None]:
        """The channel a scope posts in, checked over REST (the core asks before its lock)."""
        return await scope.checked_target(self._rest, self._config, card, resolved, failed_event="poll_target_failed")

    async def _publish(self, card_id: int, proposer_id: str, slot: int, *, maybe: Sequence[str],
                       scope_sub_id: int | None) -> uc.Scheduled:
        """Posts the winning time as a session through the session flow, with no DM to the proposer."""
        published = await self._session_flow.publish(card_id, proposer_id, slot, maybe=maybe, notify_proposer=False,
                                                     scope_sub_id=scope_sub_id)
        return uc.Scheduled(session_id=published.session_id, reason=published.reason)

    # The 🗳️ press ----------------------------------------------------------------------------------------------

    async def start(self, press: Press) -> None:
        """A 🗳️ press: posts a poll message in the card's session channel and DMs a ballot to each recipient, or refuses
        with a DM. The press's surface and the card's liveness are read here; the rest is the core's `start_poll`."""
        card = await self._db.run(lambda c: cards.get_by_id(c, press.card_id))
        if card is None or card.state != "live":
            return self._refused(press.card_id, "card")
        resolved = await self._db.run(lambda c: scope.resolve_scope(c, card, press.surface, None))
        if resolved is scope.ELSEWHERE:
            await self._elsewhere(press.user_id, card)
            return self._refused(card.id, "elsewhere")
        starts = session_flow.offered_slot_times(self._config, int(self._clock()))
        await uc.start_poll(self._deps, actor=ActorRef(self._poll_post.name, press.user_id), card_id=card.id,
                            scope_sub_id=resolved.sub_id, starts=starts)

    async def _open_poll(self, card_id: int, *, starter_id: str, presser_id: str, kind: str,
                         parent_poll_id: int | None, options: Sequence[tuple[int, str]],
                         closes_at: int | None = None, scope_sub_id: int | None = None) -> int | None:
        """Opens a poll through the core and returns its id, or None when nothing started. Used where a test opens a
        poll directly; the press path calls the core's `start_poll`."""
        result = await uc.open_poll(self._deps, card_id=card_id, starter_id=starter_id, presser_id=presser_id,
                                    kind=kind, parent_poll_id=parent_poll_id, options=options, closes_at=closes_at,
                                    scope_sub_id=scope_sub_id)
        return result.object_id if isinstance(result, Done) else None

    # The 📅 and 🔁 on a poll message ----------------------------------------------------------------------------

    async def on_poll_reaction(self, poll_id: int, user_id: str, emoji: str, channel_id: str, message_id: str) -> None:
        """A 📅 or 🔁 added to a poll message. Presses has already checked that the message is this poll's, so the poll's
        own stored ids are used for every call. The presser's reaction is removed first, whatever happens. The core
        acts only for the poll's starter or an admin, under the poll's own lock."""
        # The reaction is removed under the spelling the gateway reported (Fluxer stores U+FE0F when a client sends it).
        # The stripped name is only for comparing the action.
        name = emoji.replace("️", "")
        await self._poll_post.remove_reaction(poll_id, emoji, user_id)
        action = _ACTION_BY_EMOJI.get(name)
        if action is None:
            return
        await self._act(poll_id, user_id, action)

    async def _act(self, poll_id: int, user_id: str, action: str) -> None:
        """Runs a 📅 or 🔁 through the core. Once it has acted, the bot's own calendar and repeat reactions come off the
        closed poll message (`unseed_closed`), so the poll shows only what is still open to it."""
        result = await uc.poll_action(self._deps, actor=ActorRef(self._poll_post.name, user_id), poll_id=poll_id,
                                      action=action)
        if isinstance(result, Done):
            await self._poll_post.unseed_closed(poll_id)

    async def _schedule(self, poll_id: int, *, presser: str) -> None:
        """📅 on a closed poll by its starter or an admin, without the presser's reaction removal. Kept for callers that
        schedule a poll directly; `on_poll_reaction` is the press path."""
        await self._act(poll_id, presser, uc.SCHEDULE)

    # Voting by DM reply -----------------------------------------------------------------------------------------

    async def open_ballots(self, user_id: str) -> list[polls.Poll]:
        """The open polls where this user has a ballot. The router runs this once per DM and passes the result to
        `on_reply`, so the lookup is not repeated."""
        return await self._db.run(lambda c: [poll for poll in polls.open_ballot_polls(c, user_id)
                                             if bindings.is_bound_poll(c, poll.id)])

    async def on_reply(self, event: MessageCreate, open_polls: Sequence[polls.Poll]) -> None:
        """A DM reply from a user with open ballots (`open_polls`, from `open_ballots`). One open ballot takes the reply;
        several cannot be told apart in a DM, so the reply changes nothing and names the open polls."""
        if not open_polls:
            return
        if len(open_polls) > 1:
            log_event(log, "poll_vote", outcome="refused", reason="several_open", count=0)
            await self._answer(event.channel_id,
                               text.POLL_WHICH.format(polls=", ".join(str(p.id) for p in open_polls)))
            return
        await self.vote(event.author_id, open_polls[0].id, event.content, reply_channel_id=event.channel_id)

    async def vote(self, user_id: str, poll_id: int, content: str, *, reply_channel_id: str) -> None:
        """Parses and stores one reply through the core, then answers it in the DM it came from."""
        result = await uc.vote(self._deps, actor=ActorRef(self._poll_post.name, user_id), poll_id=poll_id,
                               content=content)
        if isinstance(result, uc.VoteRefused):
            await self._answer(reply_channel_id, _refusal_text(result))
            return
        await self._answer(reply_channel_id, text.POLL_YOUR_PICKS.format(letters=", ".join(result.letters))
                           if result.letters else text.POLL_NO_PICKS)

    async def _answer(self, channel_id: str, content: str) -> None:
        """Answers a reply in the DM it came from. A failed send is logged by its exception type and not raised: the
        reply's effect (if any) is already stored and refreshed."""
        try:
            await self._rest.send_message(channel_id, content=content, allowed_mentions={"parse": []})
        except Exception as exc:  # noqa: BLE001 - the answer is best effort; the vote it reports is already stored
            log_event(log, "poll_answer_failed", level=logging.WARNING, reason=type(exc).__name__)

    # Helpers ---------------------------------------------------------------------------------------------------

    async def _elsewhere(self, user_id: str, card: Card) -> None:
        """A press on a copy outside the games community: no poll, only a pointer to the card in the games channel."""
        guild = await self._games_guild.get()
        posted = await self._db.run(lambda c: bindings.card_message(c, card.id))
        if self._config.instance_url and guild and posted is not None:
            link = render.jump_link(text.JUMP_LABEL_CARD, self._config.instance_url, guild, posted.channel_id,
                                    posted.message_id)
            content = text.POLL_ELSEWHERE.format(link=link)
        else:
            content = text.POLL_ELSEWHERE_NO_LINK
        await notify.dm_user(self._rest, user_id, content, backoff=self._backoff)

    @staticmethod
    def _refused(card_id: int, reason: str) -> None:
        log_event(log, "poll_flow", outcome="refused", card_id=card_id, reason=reason)
