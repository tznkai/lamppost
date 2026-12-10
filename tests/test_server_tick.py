# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The server card tick in the core, through `FakeChatAdapter` only. This module never imports `fluxer_client` or
`lamppost_fluxer`, and a subprocess check proves the core tick does not load them either."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from lamppost.domain import cards, subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.resolver import StatusKind
from lamppost.jobs.server_tick import ServerTick, TickSettings
from lamppost.ports import ActorRef, PlayerCounts, PowerState, ProbeFailed, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import Board, NextSession, ServerCard
from tests.dummy_source import DummyProbe
from tests.fake_chat import Call, FakeChatAdapter

PROJECT = Path(__file__).resolve().parents[1]
ADMIN_A = ActorRef("fluxer", "1001")
ADMIN_B = ActorRef("fluxer", "1002")
ADMINS = Admins(frozenset({ADMIN_A, ADMIN_B}))
PROBE = cards.ProbeRef("dummy", "h.invalid", 27015)
MANAGER = cards.ManagerRef("fake", "srv-1")
COPY_GUILD = "3001"


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeManager:
    kind = "fake"

    def __init__(self, state: PowerState = PowerState.RUNNING) -> None:
        self.state = state

    def validate_ref(self, ref: str) -> str:
        return ref

    async def power_state(self, ref: str) -> PowerState:
        return self.state

    async def next_power_action(self, ref: str, now: Any = None) -> None:
        return None


class FailingProbe:
    kind = "dummy"

    async def probe(self, host: str, port: int, timeout: float) -> ProbeFailed:
        return ProbeFailed("timeout")


def no_sessions(conn: Any, card: cards.Card, now: int) -> tuple[None, dict[int, None]]:
    return None, {}


BOARD = SurfaceRef("board", 1)


def make_tick(db: Database, chat: FakeChatAdapter, clock: Clock, *, probes: dict[str, Any] | None = None,
              locks: CardLocks | None = None, next_sessions: Any = no_sessions,
              board_enabled: bool = False) -> ServerTick:
    return ServerTick(
        db=db, managers={"fake": FakeManager()}, probes=probes or {"dummy": DummyProbe()}, chat=chat,
        locks=locks or CardLocks(), clock=clock,
        settings=TickSettings(poll_concurrency=4, probe_timeout_seconds=3.0, probe_grace_seconds=600,
                              schedule_refresh_seconds=600.0),
        admins=ADMINS, next_sessions=next_sessions, board_enabled=board_enabled)


async def live_card(db: Database, slug: str, *, state: str = "live") -> int:
    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug=slug, title=slug.title(), author_id="1000", now=1000)
        cards.set_manager(conn, card_id, MANAGER)
        cards.set_probe(conn, card_id, PROBE)
        cards.set_state(conn, card_id, state, 1000)
        return card_id

    return await db.run(make)


async def add_copy(db: Database, card_id: int, channel_id: str, *, mode: str | None = None) -> int:
    def add(conn: Any) -> int:
        sub_id = subscriptions.add(conn, card_id, COPY_GUILD, channel_id)
        if mode is not None:
            subscriptions.set_mode_if(conn, sub_id, "redirect", mode)
            subscriptions.set_local_channel(conn, sub_id, "5001")
        return sub_id

    return await db.run(add)


async def copy_row(db: Database, sub_id: int) -> subscriptions.Subscription | None:
    return await db.run(lambda c: subscriptions.get_by_id(c, sub_id))


def server(card_id: int) -> SurfaceRef:
    return SurfaceRef("server", card_id)


def copy_surface(card_id: int, sub_id: int) -> SurfaceRef:
    return SurfaceRef("copy", card_id, scope_sub_id=sub_id)


async def test_a_live_server_is_updated_once_with_its_ready_view_of_three_of_ten(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")

    await make_tick(db, chat, Clock()).run_once({})

    [view] = chat.updates_for(server(card_id))
    assert isinstance(view, ServerCard)
    assert view.card.id == card_id
    assert view.status is not None and view.status.kind is StatusKind.READY
    assert view.status.counts == PlayerCounts(3, 10)
    assert view.scope_sub_id is None
    assert view.as_of == 1000
    assert chat.published == [card_id]


async def test_an_unchanged_second_tick_still_calls_update_and_the_adapter_decides_the_no_op(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    tick = make_tick(db, chat, Clock())

    await tick.run_once({})
    await tick.run_once({})

    assert len(chat.updates_for(server(card_id))) == 2


async def test_a_draft_or_archived_server_gets_no_update(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    draft = await live_card(db, "draft", state="draft")
    archived = await live_card(db, "old", state="archived")

    await make_tick(db, chat, Clock()).run_once({})

    assert chat.updates_for(server(draft)) == []
    assert chat.updates_for(server(archived)) == []
    assert chat.published == []


async def test_an_active_copy_gets_its_own_update_with_its_scope_for_local_and_none_for_redirect(
        tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    redirect = await add_copy(db, card_id, "4001")
    local = await add_copy(db, card_id, "4002", mode="local")
    session = NextSession(session_id=7, starts_at=2000, going=2, has_location=False)

    def next_sessions(conn: Any, card: cards.Card, now: int) -> tuple[None, dict[int, NextSession]]:
        return None, {local: session}

    await make_tick(db, chat, Clock(), next_sessions=next_sessions).run_once({})

    [redirect_view] = chat.updates_for(copy_surface(card_id, redirect))
    [local_view] = chat.updates_for(copy_surface(card_id, local))
    assert redirect_view.scope_sub_id is None
    assert local_view.scope_sub_id == local
    assert local_view.next_session == session


async def test_a_copy_refused_with_forbidden_is_paused_and_each_admin_is_told_once(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    sub = await add_copy(db, card_id, "4001")
    chat.outcomes[copy_surface(card_id, sub)] = ShowOutcome.FORBIDDEN
    tick = make_tick(db, chat, Clock())

    await tick.run_once({})

    told = chat.notices_with("copy_paused")
    assert sorted(actor.id for actor, _ in told) == ["1001", "1002"]
    assert all(notice.card_id == card_id and notice.sub_id == sub for _, notice in told)
    paused = await copy_row(db, sub)
    assert paused is not None and paused.paused

    await tick.run_once({})

    assert len(chat.updates_for(copy_surface(card_id, sub))) == 1
    assert len(chat.notices_with("copy_paused")) == 2


async def test_a_copy_whose_channel_is_gone_is_paused_with_the_channel_gone_notice(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    sub = await add_copy(db, card_id, "4001")
    chat.outcomes[copy_surface(card_id, sub)] = ShowOutcome.GONE

    await make_tick(db, chat, Clock()).run_once({})

    told = chat.notices_with("copy_channel_gone")
    assert sorted(actor.id for actor, _ in told) == ["1001", "1002"]
    paused = await copy_row(db, sub)
    assert paused is not None and paused.paused
    assert chat.notices_with("copy_paused") == []


async def test_a_probe_failing_past_the_grace_sends_one_probe_alert_per_admin(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    clock = Clock(1000.0)
    tick = make_tick(db, chat, clock, probes={"dummy": FailingProbe()})

    await tick.run_once({})
    assert chat.notices_with("probe_alert") == []      # the failure is inside the grace period

    clock.now = 1700.0                                 # 700 s later: past the 600 s grace
    await tick.run_once({})
    alerts = chat.notices_with("probe_alert")
    assert sorted(actor.id for actor, _ in alerts) == ["1001", "1002"]
    assert all(notice.card_id == card_id for _, notice in alerts)

    clock.now = 1800.0
    await tick.run_once({})
    assert len(chat.notices_with("probe_alert")) == 2


async def test_every_notice_reason_is_a_lowercase_key(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    sub = await add_copy(db, card_id, "4001")
    chat.outcomes[copy_surface(card_id, sub)] = ShowOutcome.FORBIDDEN
    clock = Clock(1000.0)
    tick = make_tick(db, chat, clock, probes={"dummy": FailingProbe()})
    await tick.run_once({})
    clock.now = 1700.0
    await tick.run_once({})

    reasons = {notice.reason for _, notice in chat.notices}
    assert reasons == {"probe_alert", "copy_paused"}
    assert all(re.fullmatch(r"[a-z_]+", reason) for reason in reasons)


async def test_a_held_card_lock_holds_back_its_update_until_it_is_released(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    locks = CardLocks()
    lock = locks.get(card_id)
    await lock.acquire()
    task = asyncio.create_task(make_tick(db, chat, Clock(), locks=locks).run_once({}))
    try:
        for _ in range(50):
            await asyncio.sleep(0)
        assert not task.done()
        assert chat.updates_for(server(card_id)) == []
    finally:
        lock.release()
    await asyncio.wait_for(task, timeout=5)

    assert len(chat.updates_for(server(card_id))) == 1


async def test_the_board_lists_the_live_cards_in_board_order_after_the_card_updates(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    beta = await live_card(db, "beta")
    alpha = await live_card(db, "alpha")
    await db.run(lambda c: c.execute("UPDATE cards SET sort_order = ? WHERE id = ?", (1, alpha)))
    await db.run(lambda c: c.execute("UPDATE cards SET sort_order = ? WHERE id = ?", (2, beta)))

    await make_tick(db, chat, Clock(), board_enabled=True).run_once({beta: 2})

    [board] = chat.updates_for(BOARD)
    assert isinstance(board, Board)
    assert [entry.card.id for entry in board.entries] == [alpha, beta]
    assert all(entry.status is not None for entry in board.entries)
    assert board.requested == {beta: 2}
    assert board.as_of == 1000
    update_order = [(call.method, call.surface) for call in chat.calls]
    assert update_order.index(("update", BOARD)) > update_order.index(("update", server(alpha)))
    assert update_order.index(("update", BOARD)) > update_order.index(("update", server(beta)))


async def test_a_disabled_board_gets_no_board_update_while_the_cards_still_update(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")

    await make_tick(db, chat, Clock(), board_enabled=False).run_once({})

    assert chat.updates_for(BOARD) == []
    assert len(chat.updates_for(server(card_id))) == 1


async def test_a_board_with_no_live_cards_is_still_updated_with_no_entries(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    await live_card(db, "draft", state="draft")

    await make_tick(db, chat, Clock(), board_enabled=True).run_once({})

    [board] = chat.updates_for(BOARD)
    assert isinstance(board, Board)
    assert board.entries == ()


def test_the_core_tick_loads_no_fluxer_module() -> None:
    code = ("import lamppost.jobs.server_tick, tests.fake_chat, sys; "
            "assert not any(m.startswith(('fluxer_client', 'lamppost_fluxer')) for m in sys.modules)")
    subprocess.run([sys.executable, "-c", code], cwd=PROJECT, check=True)


async def test_a_publish_updates_its_home_and_copy_surfaces_before_its_after_publish(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await live_card(db, "alpha")
    sub = await add_copy(db, card_id, "4001")

    await make_tick(db, chat, Clock()).run_once({})

    order = [(call.method, call.surface) for call in chat.calls]
    before_tick = order.index(("before_tick", None))
    after_publish = order.index(("after_publish", None))
    assert before_tick < order.index(("update", server(card_id))) < after_publish
    assert before_tick < order.index(("update", copy_surface(card_id, sub))) < after_publish
    assert chat.calls[after_publish] == Call("after_publish", None, card_id)
