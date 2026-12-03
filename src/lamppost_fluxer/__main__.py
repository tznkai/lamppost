# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Entry point: python -m lamppost_fluxer [run|purge]

Exit codes: 0 clean stop, 1 fatal runtime or gateway error, 2 config or usage error,
3 database refused (quarantined, schema newer than the code, or unavailable; see README).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys
import time

import aiohttp

from fluxer_client.gateway import FatalGatewayError, Gateway
from fluxer_client.rest import FluxerREST, resolve_endpoints
from fluxer_client.roles import RoleCache
from lamppost_fluxer import bindings
from lamppost_fluxer.bot import Bot
from lamppost_fluxer.card_commands import CardContext
from lamppost_fluxer.config import Config, ConfigError
from lamppost.app import open_database
from lamppost.store.db import Database, DatabaseRefused
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.policy import NonAdminLimiter
from lamppost_fluxer.admin import admins_of
from lamppost_fluxer.dm_router import DmRouter
from lamppost_fluxer.games import BotIdentity, GamesGuild
from lamppost_fluxer.interactions import Interactions
from lamppost.logs import log_event, setup_logging
from lamppost_fluxer import notify
from lamppost_fluxer.mirror_backfill import MirrorBackfill
from lamppost_fluxer.mirror_post import MirrorPost
from lamppost_fluxer.pacer import ChannelPacer
from lamppost_fluxer.poll_close import PollCloser
from lamppost_fluxer.poll_commands import PollCommands
from lamppost_fluxer.poll_flow import PollFlow
from lamppost_fluxer.poll_jobs import PollJobs
from lamppost_fluxer.poll_post import PollPost
from lamppost_fluxer.poller import Poller
from lamppost_fluxer.presses import Presses
from lamppost_fluxer.report_sink import FluxerReportSink
from lamppost.jobs.purge import purge_loop, run_purge
from lamppost.jobs.stats_jobs import StatsSweep, WeeklyReportJob
from lamppost.ports import PlaceRef
from lamppost_fluxer.seeding import Seeder
from lamppost_fluxer.session_commands import SessionCommands
from lamppost_fluxer.session_flow import SessionFlow
from lamppost_fluxer.session_jobs import SessionJobs
from lamppost_fluxer.session_chat import SessionChat
from lamppost_fluxer.session_post import SessionPost
from lamppost_sources.registry import build_sources
from lamppost_fluxer.wake import WakeRequests

log = logging.getLogger("lamppost_fluxer")

# REST calls and discovery. The gateway websocket has its own timeouts, which this
# session-wide total does not limit: aiohttp applies it to plain requests only.
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=30)
IDENTIFY_PROPERTIES = {"os": "linux", "browser": "lamppost", "device": "lamppost"}
USAGE = "usage: python -m lamppost_fluxer [run|purge]"


async def run(config: Config, db: Database) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    stop_task = asyncio.create_task(stop.wait())
    try:
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
            # Discovery can take up to HTTP_TIMEOUT per request: a stop signal must not wait for it.
            resolve_task = asyncio.create_task(resolve_endpoints(
                session, token=config.token, instance_url=config.instance_url,
                api_url=config.api_url, gateway_url=config.gateway_url))
            try:
                await asyncio.wait({resolve_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not resolve_task.done():
                    resolve_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await resolve_task
            if resolve_task.cancelled():          # a stop signal arrived first
                log_event(log, "shutting_down")
                return
            api, gateway_url = resolve_task.result()      # re-raises a discovery error
            log_event(log, "endpoints_resolved")             # URLs are instance details: not logged
            rest = FluxerREST(session, api, config.token)
            sources = build_sources(session, config.source_settings())
            # One identity, one role cache, one games-community lookup and one reaction pacer, shared by every part that
            # needs them. The seeder and the presses use the same pacer, so each channel's reaction calls share a budget.
            identity = BotIdentity()
            roles = RoleCache(rest)
            games_guild = GamesGuild(rest, config)
            pacer = ChannelPacer()
            # One DM backoff for every press reply: a user whose DM failed gets no press-reply DMs for the window.
            backoff = DmBackoff(config.dm_backoff_seconds)
            seeder = Seeder(rest=rest, pacer=pacer, db=db)
            card_ctx = CardContext(db=db, rest=rest, config=config, sources=sources, roles=roles,
                                   games_guild=games_guild, seeder=seeder, identity=identity)
            # One lock registry for the commands and the poller, so an archive never interleaves with a post.
            poller = Poller(db=db, rest=rest, sources=sources, config=config, locks=card_ctx.locks,
                            games_guild=games_guild, seeder=seeder)
            card_ctx.kick = poller.kick
            card_ctx.chat = poller.chat   # a scope or an archive deletes its messages through the chat port
            # The wake requests read the poller's statuses, so they are built after the poller and handed to it here.
            wake = WakeRequests(db=db, rest=rest, config=config, sources=sources, locks=card_ctx.locks,
                                status_of=poller.status_of, kick=poller.kick, backoff=backoff)
            poller.set_wake(wake)
            card_ctx.wake = wake
            # The both copies' mirrors: one MirrorPost for sessions and polls. A copy that enters both is back-filled
            # by the card commands, under the card lock, through the same posts.
            mirror_post = MirrorPost(db=db, rest=rest, config=config)
            session_post = SessionPost(db=db, rest=rest, config=config, pacer=pacer, backoff=backoff,
                                       mirrors=mirror_post)
            card_ctx.mirror_backfill = MirrorBackfill(db=db, config=config, session_post=session_post,
                                                      mirror_post=mirror_post)
            # The session use cases show through the poller's chat, which hands the session surfaces to `SessionChat`.
            poller.set_session_chat(SessionChat(db=db, rest=rest, config=config, session_post=session_post,
                                                backoff=backoff))
            # One limiter for every non-admin DM path: commands, replies and the calendar's DM reactions share its budget.
            limiter = NonAdminLimiter(admins_of(config))
            # The calendar flow needs the poller's kick, so it is built after the poller and before its users.
            session_flow = SessionFlow(db=db, rest=rest, config=config, locks=card_ctx.locks,
                                       session_post=session_post, games_guild=games_guild, pacer=pacer,
                                       identity=identity, backoff=backoff, limiter=limiter, kick=poller.kick,
                                       chat=poller.chat)
            # The poll posts (the one object that owns the poll messages' debounced edits) and the poll flow, which the
            # 🗳️ press and the DM replies share. Its ballots and edits go through the same poll post at shutdown.
            poll_post = PollPost(db=db, rest=rest, config=config, pacer=pacer, identity=identity, backoff=backoff,
                                 mirror_post=mirror_post)
            poll_flow = PollFlow(db=db, rest=rest, config=config, locks=card_ctx.locks, poll_post=poll_post,
                                 backoff=backoff, games_guild=games_guild, kick=poller.kick,
                                 session_flow=session_flow, mirror_post=mirror_post)
            # The poll close path (one place every close goes through) and the `!poll` commands, which share the card
            # locks and the poll post with the flow.
            poll_closer = PollCloser(db=db, locks=card_ctx.locks, poll_post=poll_post)
            poll_post.set_on_gone(poll_closer.on_message_gone)   # a deleted poll message closes the poll as removed
            card_ctx.poll_closer = poll_closer                    # `!card archive` closes the open polls through its deps
            poll_commands = PollCommands(db=db, rest=rest, config=config, locks=card_ctx.locks, poll_post=poll_post,
                                         poll_flow=poll_flow, closer=poll_closer, kick=poller.kick)
            # The timed session jobs (ends, the weekly series, the heads-up) run on each tick, and their next due time
            # shortens the poller's wait.
            session_jobs = SessionJobs(db=db, rest=rest, config=config, locks=card_ctx.locks, session_post=session_post,
                                       session_flow=session_flow, status_of=poller.status_of, kick=poller.kick,
                                       backoff=backoff)
            poller.set_session_jobs(session_jobs)
            # The timed poll jobs (the close and the halfway reminders) run on each tick, with the same close path the
            # commands use, and their next due time shortens the poller's wait.
            poll_jobs = PollJobs(db=db, rest=rest, config=config, closer=poll_closer, backoff=backoff, kick=poller.kick)
            poller.set_poll_jobs(poll_jobs)
            # The stats sweep closes each finished bucket after the server tick. The zone is the session zone, as the fold
            # uses the zone in force at the time.
            stats_sweep = StatsSweep(db=db, clock=time.time, carry_seconds=config.stats_carry_seconds,
                                     tz=config.session_time_zone)
            poller.set_stats_sweep(stats_sweep)
            # The weekly report runs right after the sweep. Its Fluxer sink draws the heatmap and edits each card and copy; the
            # announcement goes only when that sink showed a report, so without Pillow nothing is announced.
            announce_place = (PlaceRef(notify.CHAT, config.stats_announce_channel_id)
                              if config.stats_announce_channel_id is not None else None)
            # A fallback image in the board's channel arms the board check, as the announcement does: the bot's own messages
            # never reach `on_games_message`.
            # The chat is read when a fallback is posted, not here, so the sink does not depend on the poller's chat being set.
            report_sink = FluxerReportSink(db=db, rest=rest, config=config, locks=card_ctx.locks,
                                           arm_board=lambda channel_id: poller.chat.on_games_message(channel_id))
            weekly_report = WeeklyReportJob(db, sinks=(report_sink,), chats=(poller.chat,), announce_place=announce_place,
                                            spec=config.stats_weekly_at, tz=config.session_time_zone,
                                            blocks=config.stats_heatmap_blocks, clock=time.time)
            poller.set_weekly_report(weekly_report)
            session_commands = SessionCommands(db=db, rest=rest, config=config, locks=card_ctx.locks,
                                               session_post=session_post, kick=poller.kick, chat=poller.chat)
            session_post.set_on_gone(session_commands.on_message_gone)   # a deleted session message cancels it
            card_ctx.session_commands = session_commands   # `!card archive` cancels the card's upcoming sessions
            interactions = Interactions(db=db, rest=rest, config=config, locks=card_ctx.locks,
                                        games_guild=games_guild, seeder=seeder, pacer=pacer, identity=identity,
                                        roles=roles, kick=poller.kick, wake=wake, status_of=poller.status_of,
                                        session_post=session_post, backoff=backoff, session_flow=session_flow,
                                        poll_flow=poll_flow, chat=poller.chat)
            card_ctx.play_now_ender = interactions   # ending a subscription's scope ends its play-now posts
            poller.set_interactions(interactions)   # each tick ends the play-now messages that are due
            presses = Presses(db=db, rest=rest, config=config, handler=interactions, games_guild=games_guild,
                              pacer=pacer, identity=identity, backoff=backoff)
            # Every DM passes the router first: the non-admin path is rate limited, and admin heads still reach admin.handle.
            dm_router = DmRouter(config=config, rest=rest, card_ctx=card_ctx, limiter=limiter,
                                 session_flow=session_flow, session_commands=session_commands.handle,
                                 poll_flow=poll_flow, poll_commands=poll_commands.handle)
            bot = Bot(rest=rest, config=config, roles=roles, card_ctx=card_ctx,
                      on_message_delete=poller.on_message_delete, presses=presses, identity=identity,
                      on_games_message=poller.on_games_message, dm_router=dm_router,
                      on_dm_reaction=session_flow.on_dm_reaction)
            # Before the gateway connects: no DM flow or show can be in flight, so any upcoming session with no home message,
            # and any open poll with no message, is residue from an earlier run. Both are removed before the reconcile and
            # the poller's first tick see them.
            await clear_unbound_sessions(db)
            await clear_unbound_polls(db)
            gateway = Gateway(session, gateway_url, config.token, bot.on_dispatch, properties=IDENTIFY_PROPERTIES)
            gw_task = asyncio.create_task(gateway.run())
            # Started only now: a stop that won discovery above never starts a purge or the poller. The purge loop
            # purges at once, then every interval, and never ends by itself.
            purge_task = asyncio.create_task(purge_loop(
                db, config.purge_status_path, config.purge_interval_seconds, scrubber=session_post,
                retention=config.session_retention_seconds, sample_retention=config.stats_sample_retention_seconds))
            poller_task = asyncio.create_task(poller.run())
            try:
                done, _ = await asyncio.wait({gw_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
                if gw_task in done:
                    gw_task.result()      # re-raises FatalGatewayError
                    return
                log_event(log, "shutting_down")
                await gateway.stop()
            finally:
                # every exit (fatal gateway, stop, a failing stop, external cancel). The gateway task goes first, so
                # the session never closes under a live reconnect. On a fatal exit it already finished, so cancel()
                # is a no-op and awaiting it re-raises the same FatalGatewayError. The poller goes next, so no card
                # write is in flight when the session closes. The poll post goes after it: pending poll edits get a
                # short grace, then the rest are cancelled. A transaction already on the DB thread runs to commit
                # or rollback; main's db.close() waits for it.
                try:
                    gw_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await gw_task
                finally:
                    try:
                        poller_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await poller_task
                    finally:
                        try:
                            await poll_post.aclose()
                        finally:
                            purge_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await purge_task
    finally:
        stop_task.cancel()


async def clear_unbound_sessions(db: Database) -> None:
    """Once per start, before the gateway connects: removes the upcoming sessions stored but never shown, so each is gone
    before the reconcile and the session jobs run. Logs the session ids only: `session_unbound_cleared` for each removed
    session, and `session_unbound_series_ended` for each cleared weekly occurrence whose series ended because its
    predecessor was gone. A failure is logged and startup goes on; the rows stay until the next start."""
    try:
        result = await db.run(bindings.clear_unbound_upcoming)
    except Exception as exc:  # noqa: BLE001 - the rows stay for the next start; the bot still runs
        log_event(log, "session_unbound_clear_failed", level=logging.WARNING, reason=type(exc).__name__)
        return
    for session_id in result.removed:
        log_event(log, "session_unbound_cleared", session_id=session_id)
    for session_id in result.series_ended:
        log_event(log, "session_unbound_series_ended", session_id=session_id)


async def clear_unbound_polls(db: Database) -> None:
    """Once per start, before the gateway connects, as `clear_unbound_sessions`: removes the open polls stored but never shown,
    so no ballot, reminder or close reaches them. A removed runoff child leaves its parent as it is. Logs the poll ids only:
    `poll_unbound_cleared` for each removed poll. A failure is logged and startup goes on; the rows stay until the next start."""
    try:
        removed = await db.run(bindings.clear_unbound_open_polls)
    except Exception as exc:  # noqa: BLE001 - the rows stay for the next start; the bot still runs
        log_event(log, "poll_unbound_clear_failed", level=logging.WARNING, reason=type(exc).__name__)
        return
    for poll_id in removed:
        log_event(log, "poll_unbound_cleared", poll_id=poll_id)


def purge_once(config: Config, db: Database) -> int:
    """`purge` subcommand: one purge and one status write, never the network. 0 on success, 1 if the purge failed."""
    # This subcommand has no REST, so it passes no scrubber: due sessions are left in place and counted as deferred.
    result = asyncio.run(run_purge(db, config.purge_status_path, int(time.time()), scrubber=None,
                                   retention=config.session_retention_seconds,
                                   sample_retention=config.stats_sample_retention_seconds))
    return 0 if result is not None else 1


def main(argv: list[str] | None = None, *, deprecated_entry: bool = False) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "run"
    if command not in ("run", "purge") or len(args) > 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    setup_logging(config.log_level, [s for s in (config.token, config.pterodactyl_api_key) if s])
    if deprecated_entry:
        log_event(log, "deprecated_entry_point", level=logging.WARNING)
    try:
        db = open_database(config.db_path)
    except DatabaseRefused:
        return 3        # db.py already logged db_quarantined / db_quarantine_pending / db_schema_newer / db_unavailable
    except Exception:  # noqa: BLE001 - e.g. a failing migration or mkdir: redacted JSON log, never a raw traceback
        log.exception("fatal_error")
        return 1
    try:
        if command == "purge":
            return purge_once(config, db)
        asyncio.run(run(config, db))
    except FatalGatewayError:
        log_event(log, "gateway_fatal", level=logging.ERROR)
        return 1
    except Exception:  # noqa: BLE001 - last resort: log (redacted) and exit 1, never a raw traceback on stderr
        log.exception("fatal_error")
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
