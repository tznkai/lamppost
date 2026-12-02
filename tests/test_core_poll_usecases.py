# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The poll use cases and jobs of the core, run through a fake poll chat and a real database. These pin the behaviour the
adapter depends on: the member-list refusal, the store-then-show failure, the ballot and reminder backoff, and the
reachability guards (a stored poll that is not shown is never voted on, closed or reminded). The file imports nothing
from `lamppost_fluxer` or `fluxer_client`."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from lamppost.domain import cards, polls
from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.jobs.poll_jobs import PollJobs
from lamppost.ports import ActorRef, Delivery, Done, FollowersUnavailable, Notice, Refused, ShowOutcome, SurfaceRef
from lamppost.usecases import polls as uc
from lamppost.views import PollView
from tests.dbutil import open_test_db

GUILD = "2001"
CHANNEL = "1001"
ROLE = "5001"
STARTER = "3001"
VOTER = "3002"
OTHER = "3003"
ADMIN = "3009"
HOUR = 3600
NOW = 1_900_000_000 - 10 * HOUR   # the poll is started here; it closes two hours later
HALFWAY = NOW + HOUR              # the reminder time of that poll
CLOSE = NOW + 2 * HOUR            # the poll's close time
ZONE = ZoneInfo("UTC")
OK = ShowOutcome.OK
STARTS = (NOW + 3 * HOUR, NOW + 4 * HOUR)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@dataclass
class FakePollChat:
    """The poll port the core calls. A show that returns OK binds the poll, the way the adapter's binding does, and
    `is_shown` follows that binding. `probe` runs before each notice is recorded, so a test can read the store then."""
    name: str = "fake"
    members: dict[Any, list[str]] = field(default_factory=dict)
    unavailable: bool = False
    show_result: ShowOutcome = OK
    undeliverable: set[str] = field(default_factory=set)
    bound: set[int] = field(default_factory=set)
    shows: list[SurfaceRef] = field(default_factory=list)
    notices: list[tuple[str, str, int | None, dict[str, int]]] = field(default_factory=list)
    closed_polls: list[int] = field(default_factory=list)
    probe: Any = None   # async (reason, user id, poll id) -> None, awaited before a notice is recorded
    text_broken: set[int] = field(default_factory=set)   # polls whose reminder text cannot be built

    async def show(self, surface: SurfaceRef, view: PollView) -> ShowOutcome:
        self.shows.append(surface)
        if self.show_result is OK:
            self.bound.add(surface.object_id)
        return self.show_result

    async def update(self, surface: SurfaceRef, view: PollView) -> ShowOutcome:
        return OK

    async def notify(self, actor: ActorRef, notice: Notice) -> Delivery:
        if self.probe is not None:
            await self.probe(notice.reason, actor.id, notice.poll_id)
        self.notices.append((notice.reason, actor.id, notice.poll_id, dict(notice.counts)))
        if notice.reason == "poll_ballot" and actor.id in self.undeliverable:
            return Delivery.UNDELIVERABLE
        return Delivery.DELIVERED

    async def followers(self, routes: Any) -> dict[Any, Any]:
        if self.unavailable:
            raise FollowersUnavailable("MembersUnavailable")
        return {route.key: list(self.members.get(route.key, [])) for route in routes}

    async def after_publish(self, card_id: int) -> None:
        return None

    async def closed(self, closed: uc.Closed) -> None:
        self.closed_polls.append(closed.poll_id)

    async def reminder_text(self, poll_id: int, user_id: str) -> str | None:
        if poll_id in self.text_broken:
            raise RuntimeError("the text cannot be built")
        return "reminder"

    def reasons(self) -> list[str]:
        return [entry[0] for entry in self.notices]


@dataclass
class World:
    db: Any
    chat: FakePollChat
    deps: uc.Deps
    card_id: int
    clock: Clock
    backoff: DmBackoff


async def _target(card: Any, scope: Any) -> tuple[tuple[str, str] | None, str | None]:
    return (CHANNEL, GUILD), None


def _chat(**kwargs: Any) -> FakePollChat:
    """A fake chat whose follow role holds the voter and one other user, unless the test says otherwise."""
    kwargs.setdefault("members", {None: [VOTER, OTHER]})
    return FakePollChat(**kwargs)


async def _world(tmp_path: Path, *, role: bool = True, chat: FakePollChat | None = None) -> World:
    db = open_test_db(tmp_path / "poll_usecases.db")

    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        cards.set_state(conn, card_id, "live", 1)
        if role:
            cards.set_follow_role(conn, card_id, GUILD, ROLE)
        return card_id

    card_id = await db.run(make)
    clock = Clock(NOW)
    fake = _chat() if chat is None else chat
    backoff = DmBackoff(600, clock=clock)
    settings = uc.PollSettings(length_seconds=2 * HOUR, max_length_seconds=12 * HOUR, ballot_size=3,
                               max_recipients=50, reminders=True, tz=ZONE)
    deps = uc.Deps(db=db, locks=CardLocks(), chat=fake, admins=Admins(frozenset({ActorRef("fake", ADMIN)})),
                   clock=clock, settings=settings, backoff=backoff, channel_for=lambda card, scope: CHANNEL,
                   checked_target=_target, is_shown=lambda conn, poll_id: poll_id in fake.bound)
    return World(db, fake, deps, card_id, clock, backoff)


async def _start(world: World, *, starter: str = STARTER) -> Any:
    return await uc.start_poll(world.deps, actor=ActorRef("fake", starter), card_id=world.card_id,
                               scope_sub_id=None, starts=STARTS)


async def _open_polls(world: World) -> list[polls.Poll]:
    return await world.db.run(lambda c: polls.open_polls(c))


async def _ballot(world: World, poll_id: int, user_id: str) -> polls.Ballot | None:
    return await world.db.run(lambda c: polls.ballot(c, poll_id, user_id))


async def test_a_members_read_that_fails_refuses_the_start_and_tells_the_starter_to_try_later(tmp_path: Path) -> None:
    world = await _world(tmp_path, role=True, chat=_chat(unavailable=True))
    assert await _start(world) == Refused("members_unavailable")
    assert world.chat.notices == [("poll_try_later", STARTER, None, {})]
    assert await _open_polls(world) == []
    assert world.chat.shows == []


async def test_a_failed_show_deletes_the_stored_poll_and_tells_the_starter_the_post_failed(tmp_path: Path) -> None:
    world = await _world(tmp_path, chat=_chat(show_result=ShowOutcome.FAILED))
    assert await _start(world) == Refused("post")
    assert await _open_polls(world) == []   # the row is removed, so nothing is left behind
    assert world.chat.notices == [("poll_post_failed", STARTER, None, {})]


async def test_a_ballot_that_cannot_be_delivered_marks_that_ballot_dm_failed_and_no_other(tmp_path: Path) -> None:
    world = await _world(tmp_path, chat=_chat(undeliverable={VOTER}))
    result = await _start(world)
    assert isinstance(result, Done)
    poll_id = result.object_id
    voter = await _ballot(world, poll_id, VOTER)
    starter = await _ballot(world, poll_id, STARTER)
    assert voter is not None and voter.dm_failed is True
    assert starter is not None and starter.dm_failed is False


async def test_a_starter_in_backoff_gets_no_poll_at_all(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    world.backoff.failed(ActorRef("fake", STARTER))
    assert await _start(world) == Refused("backoff")
    assert await _open_polls(world) == []


async def test_a_second_open_poll_in_the_scope_is_refused_and_the_presser_is_linked_to_the_first(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    first = await _start(world)
    assert isinstance(first, Done)
    assert await _start(world, starter=OTHER) == Refused("open")
    assert ("poll_already_open", OTHER, first.object_id, {}) in world.chat.notices


async def test_a_reminder_is_marked_before_its_notice_is_sent(tmp_path: Path) -> None:
    seen: list[bool] = []
    world_holder: list[World] = []

    async def probe(reason: str, user_id: str, poll_id: int | None) -> None:
        if reason == "poll_reminder" and poll_id is not None:
            found = await world_holder[0].db.run(lambda c: polls.ballot(c, poll_id, user_id))
            seen.append(found is not None and found.reminded)

    fake = _chat(probe=probe)
    world = await _world(tmp_path, chat=fake)
    world_holder.append(world)
    await _start(world)
    world.clock.now = HALFWAY + 60
    await PollJobs(world.deps).run()
    assert seen, "the halfway reminder should reach the chat"
    assert all(seen)


async def test_a_reminder_to_a_recipient_in_backoff_is_skipped_and_left_unmarked(tmp_path: Path) -> None:
    fake = _chat()
    world = await _world(tmp_path, chat=fake)
    result = await _start(world)
    poll_id = result.object_id
    world.clock.now = HALFWAY + 60
    world.backoff.failed(ActorRef("fake", VOTER))   # the voter's DM failed just now, so the backoff holds at the reminder time
    await PollJobs(world.deps).run()
    reminded = [user for reason, user, *_ in fake.notices if reason == "poll_reminder"]
    assert VOTER not in reminded
    voter = await _ballot(world, poll_id, VOTER)
    assert voter is not None and voter.reminded is False


async def test_a_vote_on_a_stored_poll_that_is_not_shown_is_refused_as_closed(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = (await _start(world)).object_id
    world.chat.bound.discard(poll_id)   # stored, but its message is not bound
    result = await uc.vote(world.deps, actor=ActorRef("fake", VOTER), poll_id=poll_id, content="a")
    assert result == uc.VoteRefused("closed")
    assert await world.db.run(lambda c: polls.picks(c, poll_id, VOTER)) == []


async def test_the_due_close_job_leaves_a_stored_poll_that_is_not_shown_open(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = (await _start(world)).object_id
    world.chat.bound.discard(poll_id)
    world.clock.now = CLOSE + 60
    await PollJobs(world.deps).run()
    poll = await world.db.run(lambda c: polls.get(c, poll_id))
    assert poll is not None and poll.state == "open"
    assert world.chat.closed_polls == []


async def test_a_reminder_for_a_stored_poll_that_is_not_shown_is_never_sent(tmp_path: Path) -> None:
    world = await _world(tmp_path)
    poll_id = (await _start(world)).object_id
    world.chat.bound.discard(poll_id)
    world.clock.now = HALFWAY + 60
    await PollJobs(world.deps).run()
    assert [entry for entry in world.chat.notices if entry[0] == "poll_reminder"] == []
    voter = await _ballot(world, poll_id, VOTER)
    assert voter is not None and voter.reminded is False


async def test_a_reminder_whose_text_cannot_be_built_is_not_marked_and_the_other_polls_still_remind(
        tmp_path: Path) -> None:
    fake = _chat()
    world = await _world(tmp_path, chat=fake)
    broken = (await _start(world)).object_id
    fake.text_broken.add(broken)
    world.clock.now = NOW + 1
    second_card = await world.db.run(lambda c: cards.create_card(c, slug="two", title="Two", author_id=ADMIN, now=1))
    await world.db.run(lambda c: cards.set_state(c, second_card, "live", 1))
    world.card_id = second_card
    other = (await _start(world, starter=OTHER)).object_id
    world.clock.now = HALFWAY + 60
    await PollJobs(world.deps).run()
    assert [entry for entry in fake.notices if entry[0] == "poll_reminder" and entry[2] == broken] == []
    for user in (STARTER, VOTER, OTHER):
        assert (await _ballot(world, broken, user)).reminded is False
    other_ballot = await _ballot(world, other, OTHER)   # the second card's only recipient is its starter
    assert other_ballot is not None and other_ballot.reminded is True

