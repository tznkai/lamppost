# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Fluxer executor for ending a subscription's scope. The decisions (the order, the sessions, the poll, the play-now
posts, the mirrors and the outcome of each step) are the core's, in `lamppost.usecases.scopes`. This module builds the
core's dependencies from the card context, and runs the parts only the adapter can do: the scrub of a session's
message on unsubscribe, the scope-row delete, and the reaction clears after the lock.

The card's lock is held by the caller for end_scope_locked, delete_mirrors_locked and delete_scope_rows_locked. A play-now
post's reactions are cleared by end_scope_after_lock, after the lock is released, so no reactor read or removal holds it.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from lamppost.domain import sessions, subscriptions
from lamppost.logs import log_event
from lamppost.ports import ActorRef
from lamppost.usecases import scopes
from lamppost.usecases.scopes import ScopeEnded
from lamppost_fluxer import bindings

if TYPE_CHECKING:   # type-only: card_commands imports this module to end a scope, so it is not imported at run time
    from lamppost_fluxer.card_commands import CardContext

log = logging.getLogger(__name__)


class _Store:
    """The core's ScopeStore over the adapter's bindings. Each method runs inside the core's transaction."""

    def card_channel(self, conn: sqlite3.Connection, card_id: int) -> str | None:
        posted = bindings.card_message(conn, card_id)
        return None if posted is None else posted.channel_id

    def copy_posted(self, conn: sqlite3.Connection, sub_id: int) -> bool:
        return bindings.copy_message(conn, sub_id) is not None

    def forget_card(self, conn: sqlite3.Connection, card_id: int) -> None:
        bindings.forget_card_message(conn, card_id)
        bindings.clear_copy_messages(conn, card_id)

    def forget_copies(self, conn: sqlite3.Connection, sub_ids: Any) -> None:
        for sub_id in sub_ids:
            sub = subscriptions.get_by_id(conn, sub_id)
            copy = bindings.copy_message(conn, sub_id)
            if sub is not None and copy is not None:
                bindings.clear_copy_message_if(conn, sub.channel_id, copy.message_id)


_STORE = _Store()


def _require_wiring(ctx: CardContext) -> None:
    if ctx.session_commands is None or ctx.play_now_ender is None:
        raise RuntimeError("scope cleanup needs session_commands and play_now_ender on the card context")


def scope_deps(ctx: CardContext) -> scopes.ScopeDeps:
    """The core's dependencies from the card context. A surface the context does not wire is skipped by the core, as
    `!card archive` always did. The chat is required: it deletes every message."""
    if ctx.chat is None:
        raise RuntimeError("scope cleanup and archive need chat on the card context")
    return scopes.ScopeDeps(
        db=ctx.db, chat=ctx.chat, store=_STORE, clock=ctx.clock,
        sessions=None if ctx.session_commands is None else ctx.session_commands.core_deps,
        polls=None if ctx.poll_closer is None else ctx.poll_closer.deps,
        play_now=None if ctx.play_now_ender is None else ctx.play_now_ender.end_deps)


async def end_scope_locked(ctx: CardContext, card_id: int, sub_id: int, actor: str, *,
                           counts: Mapping[int, int]) -> ScopeEnded:
    """Ends everything the subscription scope owns, plus its mirrors. The caller holds ctx.locks.get(card_id).
    `counts` maps the scope's live play-now ids to the reactor counts the caller read before taking the lock."""
    _require_wiring(ctx)
    return await scopes.end_scope_locked(scope_deps(ctx), card_id=card_id, sub_id=sub_id,
                                         actor=ActorRef("fluxer", actor), counts=counts)


async def end_scope_after_lock(ctx: CardContext, ended: ScopeEnded) -> None:
    """Clears the reactions of the ended play-now posts and their mirrors. Call after the card's lock is released."""
    _require_wiring(ctx)
    await ctx.play_now_ender.clear_reactions(ended.clears)


async def delete_mirrors_locked(ctx: CardContext, sub_id: int) -> tuple[str, ...]:
    """Retires every mirror of the subscription and forgets its rows. Returns the channels where a mirror was left
    behind. The caller holds the card's lock."""
    return await scopes.retire_mirrors_locked(scope_deps(ctx), sub_id)


async def delete_scope_rows_locked(ctx: CardContext, sub_id: int) -> None:
    """Unsubscribe only. Scrubs each of the scope's session messages, as purge does, so no location stays in Fluxer,
    then deletes the scope's play-now, poll and session rows in one transaction. RSVPs, options, ballots, votes and
    mirrors cascade. The caller deletes the subscription row after this. The caller holds the card's lock."""
    _require_wiring(ctx)
    scoped = await ctx.db.run(lambda c: sessions.list_for_scope(c, sub_id))
    for session in scoped:
        try:
            await ctx.session_commands.scrub(session)
        except Exception as exc:  # noqa: BLE001 - a failed scrub is logged; the delete still runs, as in purge
            log_event(log, "session_scrub_failed", level=logging.WARNING, session_id=session.id,
                      reason=type(exc).__name__)
    await ctx.db.run(lambda c: _delete_scope_rows_tx(c, sub_id))


_SCOPE_ROW_QUERIES = ("SELECT 1 FROM play_now WHERE scope_sub_id = ? LIMIT 1",
                      "SELECT 1 FROM polls WHERE scope_sub_id = ? LIMIT 1",
                      "SELECT 1 FROM sessions WHERE scope_sub_id = ? LIMIT 1")


def has_scope_rows(conn: Any, sub_id: int) -> bool:
    """Whether the subscription owns any session, poll or play-now row, in any state."""
    return any(conn.execute(query, (sub_id,)).fetchone() is not None for query in _SCOPE_ROW_QUERIES)


def _delete_scope_rows_tx(conn: Any, sub_id: int) -> None:
    conn.execute("DELETE FROM play_now WHERE scope_sub_id = ?", (sub_id,))
    conn.execute("DELETE FROM polls WHERE scope_sub_id = ?", (sub_id,))
    conn.execute("DELETE FROM sessions WHERE scope_sub_id = ?", (sub_id,))
