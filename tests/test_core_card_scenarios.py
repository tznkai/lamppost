# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Card, copy and board scenarios on one database and one clock, through `ServerTick` and `FakeChatAdapter` only.

The module imports only `lamppost.*` and `tests.fake_chat` (plus the test dummy probe). The first test proves in a
subprocess that importing the core tick and the fake chat loads no `fluxer_client` or `lamppost_fluxer` module.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from lamppost.domain import cards, subscriptions
from lamppost.domain.locks import CardLocks
from lamppost.domain.policy import Admins
from lamppost.domain.resolver import StatusKind
from lamppost.jobs.server_tick import ServerTick, TickSettings
from lamppost.ports import ActorRef, PowerState, ShowOutcome, SurfaceRef
from lamppost.store.db import Database
from lamppost.views import Board, NextSession, ServerCard
from tests.dummy_source import DummyProbe
from tests.fake_chat import FakeChatAdapter

PROJECT = Path(__file__).resolve().parents[1]
ADMIN_A = ActorRef("fluxer", "1001")
ADMIN_B = ActorRef("fluxer", "1002")
ADMINS = Admins(frozenset({ADMIN_A, ADMIN_B}))
PROBE = cards.ProbeRef("dummy", "h.invalid", 27015)
COPY_GUILD = "3001"
COPY_CHANNEL = "4001"
BOARD = SurfaceRef("board", 1)
SESSION = NextSession(session_id=7, starts_at=2000, going=2, has_location=False)


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeManager:
    """Reports each reference's own power state, so one card can change while another holds."""
    kind = "fake"

    def __init__(self) -> None:
        self.states: dict[str, PowerState] = {}

    def validate_ref(self, ref: str) -> str:
        return ref

    async def power_state(self, ref: str) -> PowerState:
        return self.states.get(ref, PowerState.RUNNING)

    async def next_power_action(self, ref: str, now: Any = None) -> None:
        return None


def scope_sessions(conn: Any, card: cards.Card, now: int) -> tuple[None, dict[int, NextSession]]:
    """Gives every active local or both copy its own next session, and the home card none."""
    return None, {sub.id: SESSION for sub in subscriptions.list_scopes(conn, card.id)}


def make_tick(db: Database, chat: FakeChatAdapter, clock: Clock, manager: FakeManager, *,
              board_enabled: bool = False) -> ServerTick:
    return ServerTick(
        db=db, managers={"fake": manager}, probes={"dummy": DummyProbe()}, chat=chat,
        locks=CardLocks(), clock=clock,
        settings=TickSettings(poll_concurrency=4, probe_timeout_seconds=3.0, probe_grace_seconds=600,
                              schedule_refresh_seconds=600.0),
        admins=ADMINS, next_sessions=scope_sessions, board_enabled=board_enabled)


async def create(db: Database, slug: str, *, ref: str, sort_order: int = 0) -> int:
    """A draft card with a manager and a probe, created through the core store."""
    def make(conn: Any) -> int:
        card_id = cards.create_card(conn, slug=slug, title=slug.title(), author_id="1000", now=1000)
        cards.set_manager(conn, card_id, cards.ManagerRef("fake", ref))
        cards.set_probe(conn, card_id, PROBE)
        conn.execute("UPDATE cards SET sort_order = ? WHERE id = ?", (sort_order, card_id))
        return card_id

    return await db.run(make)


async def publish_live(db: Database, card_id: int) -> None:
    await db.run(lambda c: cards.set_state(c, card_id, "live", 1000))


async def add_copy(db: Database, card_id: int) -> int:
    return await db.run(lambda c: subscriptions.add(c, card_id, COPY_GUILD, COPY_CHANNEL))


def server(card_id: int) -> SurfaceRef:
    return SurfaceRef("server", card_id)


def copy_surface(card_id: int, sub_id: int) -> SurfaceRef:
    return SurfaceRef("copy", card_id, scope_sub_id=sub_id)


def test_the_core_scenarios_load_no_fluxer_module() -> None:
    code = ("import lamppost.jobs.server_tick, tests.fake_chat, sys; "
            "assert not any(m.startswith(('fluxer_client', 'lamppost_fluxer')) for m in sys.modules)")
    subprocess.run([sys.executable, "-c", code], cwd=PROJECT, check=True)


async def test_a_card_is_drafted_then_published_live_and_then_shown(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    manager = FakeManager()
    card_id = await create(db, "alpha", ref="srv-alpha")
    tick = make_tick(db, chat, Clock(), manager)

    await tick.run_once({})
    assert chat.updates_for(server(card_id)) == []      # a draft is not posted

    await publish_live(db, card_id)
    await tick.run_once({})

    [view] = chat.updates_for(server(card_id))
    assert isinstance(view, ServerCard)
    assert view.status is not None and view.status.kind is StatusKind.READY
    assert chat.last_view(server(card_id)) == view


async def test_a_redirect_copy_switched_to_local_changes_its_view_to_its_own_scope(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await create(db, "alpha", ref="srv-alpha")
    await publish_live(db, card_id)
    sub = await add_copy(db, card_id)
    tick = make_tick(db, chat, Clock(), FakeManager())

    await tick.run_once({})
    redirect_view = chat.last_view(copy_surface(card_id, sub))
    assert isinstance(redirect_view, ServerCard)
    assert redirect_view.scope_sub_id is None
    assert redirect_view.next_session is None

    def switch(conn: Any) -> None:
        assert subscriptions.set_mode_if(conn, sub, "redirect", "local")
        subscriptions.set_local_channel(conn, sub, "5001")

    await db.run(switch)
    await tick.run_once({})

    local_view = chat.last_view(copy_surface(card_id, sub))
    assert isinstance(local_view, ServerCard)
    assert local_view.scope_sub_id == sub
    assert local_view.next_session == SESSION
    assert len(chat.updates_for(copy_surface(card_id, sub))) == 2


async def test_a_copy_refused_with_forbidden_is_paused_then_resumed_and_updated_again(tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    card_id = await create(db, "alpha", ref="srv-alpha")
    await publish_live(db, card_id)
    sub = await add_copy(db, card_id)
    chat.outcomes[copy_surface(card_id, sub)] = ShowOutcome.FORBIDDEN
    tick = make_tick(db, chat, Clock(), FakeManager())

    await tick.run_once({})
    assert len(chat.updates_for(copy_surface(card_id, sub))) == 1
    assert sorted(actor.id for actor, _ in chat.notices_with("copy_paused")) == ["1001", "1002"]
    paused = await db.run(lambda c: subscriptions.get_by_id(c, sub))
    assert paused is not None and paused.paused

    await tick.run_once({})
    assert len(chat.updates_for(copy_surface(card_id, sub))) == 1   # a paused copy is not updated

    assert await db.run(lambda c: subscriptions.resume(c, card_id, COPY_CHANNEL)) is True
    await tick.run_once({})
    assert len(chat.updates_for(copy_surface(card_id, sub))) == 2
    assert len(chat.notices_with("copy_paused")) == 2               # no new admin notice on the resumed update


async def test_the_board_lists_two_cards_in_sort_order_and_shows_a_status_change_on_the_next_tick(
        tmp_path: Path) -> None:
    db = Database.open(tmp_path / "lamppost.db", ())
    chat = FakeChatAdapter()
    manager = FakeManager()
    beta = await create(db, "beta", ref="srv-beta", sort_order=2)
    alpha = await create(db, "alpha", ref="srv-alpha", sort_order=1)
    await publish_live(db, beta)
    await publish_live(db, alpha)
    tick = make_tick(db, chat, Clock(), manager, board_enabled=True)

    await tick.run_once({})
    [first] = chat.updates_for(BOARD)
    assert isinstance(first, Board)
    assert [entry.card.id for entry in first.entries] == [alpha, beta]
    assert all(entry.status is not None and entry.status.kind is StatusKind.READY for entry in first.entries)

    manager.states["srv-alpha"] = PowerState.OFFLINE               # only alpha changes
    await tick.run_once({})
    [_, second] = chat.updates_for(BOARD)
    assert isinstance(second, Board)
    assert [entry.card.id for entry in second.entries] == [alpha, beta]
    alpha_status = second.entries[0].status
    assert alpha_status is not None and alpha_status.kind is not StatusKind.READY
    assert second.entries[1].status is not None and second.entries[1].status.kind is StatusKind.READY
    alpha_server = chat.updates_for(server(alpha))[-1]
    assert isinstance(alpha_server, ServerCard) and alpha_server.status == alpha_status
