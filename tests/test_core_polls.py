# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The poll use cases, run through `FakeChatAdapter` and a real database: approval votes, the close at closes_at, the
runoff and its close boundary, the schedule-winner link, and one ballot that backoff keeps from being sent. The file
imports nothing from `lamppost_fluxer` or `fluxer_client`: the core must run these flows on its own.

The approval, runoff and backoff cases that the older poll file already covers (the members refusal, the failed show,
the second open poll, the reminders) are not repeated here.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from lamppost.domain import cards, poll_letters, polls
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.jobs.poll_jobs import PollJobs
from lamppost.ports import ActorRef, Done, Refused, SurfaceRef
from lamppost.usecases import polls as uc
from lamppost.usecases import sessions as uc_sessions
from lamppost.views import SessionView
from tests.dbutil import open_test_db
from tests.fake_chat import FakeChatAdapter

PROJECT = Path(__file__).resolve().parent.parent

GUILD = "2001"
CHANNEL = "1001"
ROLE = "5001"
STARTER = "3001"
VOTER = "3002"
OTHER = "3003"
ALT1 = "3004"
ALT2 = "3005"
ADMIN = "3009"
HOUR = 3600
NOW = 1_900_000_000
CLOSE = NOW + 2 * HOUR          # the poll started at NOW closes here
ZONE = ZoneInfo("UTC")
MIN_LEAD = HOUR                 # an option must be this far away when the poll closes, or it is not usable
RUNOFF_MARGIN = 600             # the runoff's own margin before its earliest candidate
FOLLOWERS = (VOTER, OTHER, ALT1, ALT2)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@dataclass
class World:
    db: Any
    fake: FakeChatAdapter
    deps: uc.Deps
    card_id: int
    clock: Clock
    backoff: DmBackoff


async def _target(card: Any, scope: Any) -> tuple[tuple[str, str] | None, str | None]:
    return (CHANNEL, GUILD), None


async def _world(tmp_path: Path, name: str = "polls.db", *, followers: tuple[str, ...] = FOLLOWERS) -> World:
    db = open_test_db(tmp_path / name)

    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        cards.set_follow_role(conn, card_id, GUILD, ROLE)
        return card_id

    card_id = await db.run(make)
    clock = Clock(NOW)
    fake = FakeChatAdapter()
    fake.followers_by_key = {None: list(followers)}
    backoff = DmBackoff(600, clock=clock)
    settings = uc.PollSettings(length_seconds=2 * HOUR, max_length_seconds=12 * HOUR, ballot_size=3,
                               max_recipients=50, reminders=True, tz=ZONE)
    deps = uc.Deps(db=db, locks=CardLocks(), chat=fake, admins=Admins(frozenset({ActorRef("fake", ADMIN)})),
                   clock=clock, settings=settings, backoff=backoff, channel_for=lambda card, scope: CHANNEL,
                   checked_target=_target,
                   is_shown=lambda conn, poll_id: SurfaceRef("poll", poll_id, None) in fake.shown)
    return World(db, fake, deps, card_id, clock, backoff)


def _with_sessions(world: World) -> World:
    """Wires the schedule's publish through the core's session use case, as the adapter's session flow does: the winning
    time is stored as a session the starter proposes, with the voters as maybe, and it is shown through the fake."""
    sessions_deps = uc_sessions.Deps(
        db=world.db, locks=world.deps.locks, chat=world.fake, admins=Admins(frozenset()), clock=world.clock,
        settings=uc_sessions.SessionSettings(length_seconds=HOUR), channel_for=lambda card, scope: CHANNEL,
        origins=uc_sessions.NoOrigins())

    async def publish(card_id: int, proposer_id: str, starts_at: int, *, maybe: list[str],
                      scope_sub_id: int | None) -> uc.Scheduled:
        result = await uc_sessions.propose_session(
            sessions_deps, actor=ActorRef("fake", proposer_id), card_id=card_id, scope_sub_id=scope_sub_id,
            slot=starts_at, channel_id=CHANNEL, guild_id=GUILD, maybe=maybe)
        if isinstance(result, Done):
            return uc.Scheduled(session_id=result.object_id)
        return uc.Scheduled(reason=result.reason)

    return replace(world, deps=replace(world.deps, publish=publish))


async def _start(world: World, *, starts: tuple[int, ...], starter: str = STARTER) -> int:
    result = await uc.start_poll(world.deps, actor=ActorRef("fake", starter), card_id=world.card_id,
                                 scope_sub_id=None, starts=starts)
    assert isinstance(result, Done), result
    return result.object_id


async def _vote(world: World, poll_id: int, user_id: str, content: str) -> uc.Voted:
    result = await uc.vote(world.deps, actor=ActorRef("fake", user_id), poll_id=poll_id, content=content)
    assert isinstance(result, uc.Voted), result
    return result


async def _closed_poll(world: World, poll_id: int, votes: list[tuple[str, str]]) -> None:
    """Records the votes at NOW, then closes the poll at CLOSE with the card lock, as the poller does."""
    for user_id, content in votes:
        await _vote(world, poll_id, user_id, content)
    world.clock.now = CLOSE
    assert await uc.close_poll(world.deps, poll_id=poll_id) is not None


async def _options(world: World, poll_id: int) -> list[polls.PollOption]:
    return await world.db.run(lambda c: polls.options(c, poll_id))


async def _poll(world: World, poll_id: int) -> polls.Poll:
    poll = await world.db.run(lambda c: polls.get(c, poll_id))
    assert poll is not None
    return poll


async def _letter_of_start(world: World, poll_id: int) -> dict[int, str]:
    """Maps each option's start time to its letter on this poll."""
    return {option.starts_at: poll_letters.letter(option.position) for option in await _options(world, poll_id)}


def _ballot_recipients(world: World, poll_id: int) -> list[str]:
    return [actor.id for actor, notice in world.fake.notices
            if notice.reason == "poll_ballot" and notice.poll_id == poll_id]


def _typed(ts: int) -> str:
    return datetime.fromtimestamp(ts, ZONE).strftime("%Y-%m-%d %H:%M")


def test_the_poll_scenarios_load_no_fluxer_module() -> None:
    code = ("import lamppost.usecases.polls, lamppost.jobs.poll_jobs, tests.fake_chat, sys; "
            "assert not any(m.startswith(('fluxer_client', 'lamppost_fluxer')) for m in sys.modules)")
    subprocess.run([sys.executable, "-c", code], cwd=PROJECT, check=True)


# Approval ------------------------------------------------------------------------------------------------------------

async def test_a_start_with_three_followers_sends_one_ballot_to_each_and_to_the_starter_and_shows_one_poll(
        tmp_path: Path) -> None:
    world = await _world(tmp_path, followers=(VOTER, OTHER, ALT1))
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    assert sorted(_ballot_recipients(world, poll_id), key=int) == [STARTER, VOTER, OTHER, ALT1]
    poll_shows = [surface for surface in world.fake.shown if surface.kind == "poll"]
    assert poll_shows == [SurfaceRef("poll", poll_id, None)]


async def test_a_vote_with_letters_records_the_picks_and_refreshes_the_message(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    first, second = await _options(world, poll_id)
    result = await _vote(world, poll_id, VOTER, "b, a")
    assert result == uc.Voted(letters=("b", "a"), added=0)
    assert sorted(await world.db.run(lambda c: polls.picks(c, poll_id, VOTER))) == sorted([first.id, second.id])
    refreshed = world.fake.updates_for(SurfaceRef("poll", poll_id, None))
    assert refreshed and refreshed[-1].votes[-1].user_id == VOTER


async def test_a_typed_time_in_a_vote_adds_an_option_and_the_voter_picks_it(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    typed = (NOW + 9 * HOUR) // 60 * 60   # a typed time is read to the minute
    result = await _vote(world, poll_id, VOTER, f"a, {_typed(typed)}")
    assert result == uc.Voted(letters=("a", "c"), added=1)
    assert sorted(option.starts_at for option in await _options(world, poll_id)) == [
        NOW + 6 * HOUR, NOW + 7 * HOUR, typed]


async def test_a_vote_on_a_closed_poll_is_refused_as_closed(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    await _closed_poll(world, poll_id, [(VOTER, "a")])
    late = await uc.vote(world.deps, actor=ActorRef("fake", OTHER), poll_id=poll_id, content="a")
    assert late == uc.VoteRefused("closed")


async def test_a_vote_from_someone_who_was_not_offered_the_ballot_is_refused(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    outsider = await uc.vote(world.deps, actor=ActorRef("fake", "3999"), poll_id=poll_id, content="a")
    assert outsider == uc.VoteRefused("not_recipient")


async def test_the_due_close_job_closes_the_poll_at_closes_at_with_the_approval_winner(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    first, second = await _options(world, poll_id)
    await _vote(world, poll_id, VOTER, "a")
    await _vote(world, poll_id, OTHER, "a")
    await _vote(world, poll_id, STARTER, "b")
    jobs = PollJobs(world.deps)
    world.clock.now = CLOSE - 1
    await jobs.run()
    assert (await _poll(world, poll_id)).state == "open"   # not yet due
    world.clock.now = CLOSE
    await jobs.run()
    poll = await _poll(world, poll_id)
    assert (poll.state, poll.outcome, poll.winner_option_id) == ("closed", "winner", first.id)
    assert world.fake.closed_events == [uc.Closed(poll_id, world.card_id, "winner")]
    assert second.id != first.id


# Runoff --------------------------------------------------------------------------------------------------------------

async def _runoff_parent(world: World, first_offset: int) -> int:
    """A closed approval poll whose three options start at CLOSE + first_offset, 9 h and 10 h, each with one vote."""
    poll_id = await _start(world, starts=(CLOSE + first_offset, CLOSE + 9 * HOUR, CLOSE + 10 * HOUR))
    await _closed_poll(world, poll_id, [(VOTER, "a"), (OTHER, "b"), (ALT1, "c")])
    return poll_id


async def _runoff(world: World, poll_id: int) -> uc.Done | uc.Refused:
    world.clock.now = CLOSE
    return await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=poll_id, action=uc.RUNOFF)


async def test_a_runoff_closing_899_seconds_after_now_is_refused_as_too_soon(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    parent = await _runoff_parent(world, first_offset=5099)   # earliest - 1 h - 10 min = CLOSE + 899
    assert await _runoff(world, parent) == Refused("too_soon")
    assert await world.db.run(lambda c: polls.child_of(c, parent)) is None
    assert world.fake.notices_with("poll_runoff_too_soon")[0][0] == ActorRef("fake", STARTER)


async def test_a_runoff_closing_900_seconds_after_now_is_opened_and_closes_then(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    parent = await _runoff_parent(world, first_offset=5100)   # earliest - 1 h - 10 min = CLOSE + 900
    result = await _runoff(world, parent)
    assert isinstance(result, Done)
    child = await _poll(world, result.object_id)
    assert (child.kind, child.parent_poll_id, child.starter_id) == ("runoff", parent, STARTER)
    assert child.closes_at == CLOSE + 900   # min(CLOSE + 2 h, CLOSE + 5100 - 3600 - 600)
    assert sorted(o.starts_at for o in await _options(world, child.id)) == [
        CLOSE + 5100, CLOSE + 9 * HOUR, CLOSE + 10 * HOUR]


async def test_a_runoff_closes_at_the_poll_length_when_the_earliest_candidate_is_far_off(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    parent = await _runoff_parent(world, first_offset=8 * HOUR)
    result = await _runoff(world, parent)
    assert isinstance(result, Done)
    # min(now + POLL_LENGTH_SECONDS, earliest - 3600 - 600): here the poll length is the earlier of the two.
    assert (await _poll(world, result.object_id)).closes_at == min(CLOSE + 2 * HOUR,
                                                                   CLOSE + 8 * HOUR - MIN_LEAD - RUNOFF_MARGIN)


async def test_a_runoff_with_only_one_voted_time_is_refused(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(CLOSE + 5100, CLOSE + 9 * HOUR))
    await _closed_poll(world, poll_id, [(VOTER, "a")])
    assert await _runoff(world, poll_id) == Refused("needs_two")
    assert await world.db.run(lambda c: polls.child_of(c, poll_id)) is None


async def test_instant_runoff_picks_the_first_choice_majority_on_close_not_the_approval_count(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    parent = await _runoff_parent(world, first_offset=5100)
    child = (await _runoff(world, parent)).object_id
    letters = await _letter_of_start(world, child)
    early, mid, late = CLOSE + 5100, CLOSE + 9 * HOUR, CLOSE + 10 * HOUR
    # Three ballots rank early first, two rank mid first. Every ballot ranks late second, so late has five approvals
    # and would win an approval count, while early has the first-choice majority of three of five.
    ballots = [(STARTER, f"{letters[early]}, {letters[late]}"), (VOTER, f"{letters[early]}, {letters[late]}"),
               (ALT1, f"{letters[early]}, {letters[late]}"), (OTHER, f"{letters[mid]}, {letters[late]}"),
               (ALT2, f"{letters[mid]}, {letters[late]}")]
    world.clock.now = CLOSE
    for user_id, content in ballots:
        await _vote(world, child, user_id, content)
    assert await uc.close_poll(world.deps, poll_id=child) is not None
    poll = await _poll(world, child)
    early_id = next(o.id for o in await _options(world, child) if o.starts_at == early)
    assert (poll.outcome, poll.winner_option_id) == ("winner", early_id)


async def test_a_runoff_child_can_be_scheduled_but_its_parent_cannot_once_the_runoff_exists(tmp_path: Path) -> None:
    world = _with_sessions(await _world(tmp_path))
    parent = await _runoff_parent(world, first_offset=5100)
    child = (await _runoff(world, parent)).object_id
    world.clock.now = CLOSE
    letters = await _letter_of_start(world, child)
    early = CLOSE + 5100
    for user_id in (STARTER, VOTER, OTHER, ALT1, ALT2):
        await _vote(world, child, user_id, letters[early])
    await uc.close_poll(world.deps, poll_id=child)
    refused = await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=parent, action=uc.SCHEDULE)
    assert refused == Refused("runoff_exists")
    assert (await _poll(world, parent)).session_id is None
    own = await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=child, action=uc.SCHEDULE)
    assert own == Done(child)
    assert (await _poll(world, child)).session_id is not None


# Schedule winner -----------------------------------------------------------------------------------------------------

async def _winner(world: World) -> int:
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    await _closed_poll(world, poll_id, [(VOTER, "a"), (OTHER, "a"), (STARTER, "b")])
    return poll_id


async def test_the_starter_schedules_the_winner_as_one_session_with_the_voters_as_maybe(tmp_path: Path) -> None:
    world = _with_sessions(await _world(tmp_path))
    poll_id = await _winner(world)
    assert await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=poll_id,
                                action=uc.SCHEDULE) == Done(poll_id)
    session_id = (await _poll(world, poll_id)).session_id
    assert session_id is not None                                             # the winner is linked to the session
    session_shows = [surface for surface in world.fake.shown if surface.kind == "session"]
    assert session_shows == [SurfaceRef("session", session_id, None)]
    view = world.fake.shown[SurfaceRef("session", session_id, None)]
    assert isinstance(view, SessionView)
    assert view.session.starts_at == NOW + 6 * HOUR
    assert {actor.id for actor in view.maybe} == {VOTER, OTHER}


async def test_a_second_schedule_of_the_same_poll_is_refused_and_makes_no_second_session(tmp_path: Path) -> None:
    world = _with_sessions(await _world(tmp_path))
    poll_id = await _winner(world)
    await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=poll_id, action=uc.SCHEDULE)
    again = await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=poll_id, action=uc.SCHEDULE)
    assert again == Refused("not_schedulable")
    assert len([surface for surface in world.fake.shown if surface.kind == "session"]) == 1


async def test_a_voter_cannot_schedule_but_an_admin_can(tmp_path: Path) -> None:
    world = _with_sessions(await _world(tmp_path))
    poll_id = await _winner(world)
    assert await uc.poll_action(world.deps, actor=ActorRef("fake", VOTER), poll_id=poll_id,
                                action=uc.SCHEDULE) == Refused("not_allowed")
    assert (await _poll(world, poll_id)).session_id is None
    assert await uc.poll_action(world.deps, actor=ActorRef("fake", ADMIN), poll_id=poll_id,
                                action=uc.SCHEDULE) == Done(poll_id)


async def test_a_winner_less_than_an_hour_away_is_not_scheduled(tmp_path: Path) -> None:
    world = _with_sessions(await _world(tmp_path))
    poll_id = await _start(world, starts=(CLOSE + 2 * HOUR, CLOSE + 3 * HOUR))
    await _closed_poll(world, poll_id, [(VOTER, "a")])
    world.clock.now = CLOSE + 2 * HOUR - 1800                  # half an hour before the winner
    assert await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=poll_id,
                                action=uc.SCHEDULE) == Refused("too_late")
    assert (await _poll(world, poll_id)).session_id is None


async def test_a_runoff_is_refused_once_the_winner_is_scheduled(tmp_path: Path) -> None:
    world = _with_sessions(await _world(tmp_path))
    parent = await _runoff_parent(world, first_offset=5100)
    await uc.poll_action(world.deps, actor=ActorRef("fake", STARTER), poll_id=parent, action=uc.SCHEDULE)
    assert (await _poll(world, parent)).session_id is not None
    assert await _runoff(world, parent) == Refused("scheduled")
    assert await world.db.run(lambda c: polls.child_of(c, parent)) is None


# Backoff -------------------------------------------------------------------------------------------------------------

async def test_a_ballot_to_a_user_whose_dm_failed_recently_is_not_sent_and_is_marked_dm_failed(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    world.fake.backoff = world.backoff
    world.fake.undeliverable = {VOTER}                          # VOTER's first ballot cannot be delivered
    first = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    voter_first = await world.db.run(lambda c: polls.ballot(c, first, VOTER))
    assert voter_first is not None and voter_first.dm_failed is True
    assert world.backoff.blocked(ActorRef("fake", VOTER))
    assert await uc.close_poll(world.deps, poll_id=first) is not None   # close the first poll; the clock stays at NOW

    world.fake.undeliverable = set()                            # the next DM would now succeed, but backoff holds it
    second = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    voter_second = await world.db.run(lambda c: polls.ballot(c, second, VOTER))
    other_second = await world.db.run(lambda c: polls.ballot(c, second, OTHER))
    assert voter_second is not None and voter_second.dm_failed is True
    assert other_second is not None and other_second.dm_failed is False
    assert [actor for actor, notice in world.fake.skipped if notice.poll_id == second] == [ActorRef("fake", VOTER)]
    assert _ballot_recipients(world, second) == [STARTER, OTHER, ALT1, ALT2]   # no DM was attempted to VOTER


# Stored but not shown ------------------------------------------------------------------------------------------------

async def _stored_unbound(world: World, *, scope_sub_id: int | None = None) -> int:
    """A poll stored the way a start stores it, with no message shown, so the core's `is_shown` is False for it."""
    poll_id = await world.db.run(lambda c: polls.create(
        c, card_id=world.card_id, guild_id=GUILD, channel_id=CHANNEL, starter_id=STARTER, kind="approval",
        parent_poll_id=None, now=NOW, closes_at=CLOSE, ballot_size=3, scope_sub_id=scope_sub_id,
        options=[(NOW + 6 * HOUR, "offered"), (NOW + 7 * HOUR, "offered")],
        recipients=[STARTER, VOTER, OTHER]))
    assert poll_id is not None
    assert SurfaceRef("poll", poll_id, None) not in world.fake.shown
    return poll_id


async def test_a_vote_on_a_stored_poll_with_no_message_is_refused_as_closed(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _stored_unbound(world)
    result = await uc.vote(world.deps, actor=ActorRef("fake", VOTER), poll_id=poll_id, content="a")
    assert result == uc.VoteRefused("closed")
    assert await world.db.run(lambda c: polls.picks(c, poll_id, VOTER)) == []


async def test_the_due_close_job_leaves_a_stored_poll_with_no_message_open(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _stored_unbound(world)
    world.clock.now = CLOSE
    await PollJobs(world.deps).run()
    assert (await _poll(world, poll_id)).state == "open"
    assert world.fake.closed_events == []


async def test_the_halfway_reminder_reaches_a_shown_poll_and_marks_its_ballot(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _start(world, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    world.clock.now = NOW + HOUR   # the halfway time of a poll that closes at CLOSE
    await PollJobs(world.deps).run()
    assert [actor.id for actor, notice in world.fake.notices
            if notice.reason == "poll_reminder" and notice.poll_id == poll_id] == [STARTER, VOTER, OTHER, ALT1, ALT2]
    voter = await world.db.run(lambda c: polls.ballot(c, poll_id, VOTER))
    assert voter is not None and voter.reminded is True


async def test_the_halfway_reminder_skips_a_stored_poll_with_no_message_and_leaves_its_ballots_unmarked(
        tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = await _stored_unbound(world)
    world.clock.now = NOW + HOUR   # the halfway time: due for a shown poll, so only the binding keeps it back
    await PollJobs(world.deps).run()
    assert [notice for _, notice in world.fake.notices if notice.reason == "poll_reminder"] == []
    ballots = [await world.db.run(lambda c, uid=uid: polls.ballot(c, poll_id, uid)) for uid in (STARTER, VOTER, OTHER)]
    assert all(ballot is not None and ballot.reminded is False for ballot in ballots)


async def test_a_start_gets_the_post_failed_reply_while_an_unbound_leftover_of_a_failed_undo_holds_the_scope(
        tmp_path: Path) -> None:
    world = await _world(tmp_path)
    await _stored_unbound(world)
    result = await uc.start_poll(world.deps, actor=ActorRef("fake", STARTER), card_id=world.card_id,
                                 scope_sub_id=None, starts=(NOW + 6 * HOUR, NOW + 7 * HOUR))
    assert result == Refused("open")   # the leftover holds the scope until startup removes it
    reasons = [notice.reason for _, notice in world.fake.notices]
    assert "poll_already_open" not in reasons   # it has no message to link
    assert reasons.count("poll_post_failed") == 1   # the earlier post failed; the presser can try again later
