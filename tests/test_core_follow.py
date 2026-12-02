# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The follow intent as a core use case, on a real database. These pin which role a bell press toggles: the scope's own
subscription role wins, the card's follow role serves a home press, and a press with no role, on an elsewhere surface,
with no games community or on a card that is not live is refused. The file imports nothing from `lamppost_fluxer` or
`fluxer_client`.
"""

from __future__ import annotations

from pathlib import Path

from lamppost.domain import cards, subscriptions
from lamppost.domain.scope import ELSEWHERE, Scope, home_scope, scope_for_sub
from lamppost.ports import ActorRef, Done, PlaceRef, Refused, RoleRef
from lamppost.usecases import follow as uc_follow
from tests.dbutil import open_test_db

GUILD = "2001"
FAR = "2002"
CHANNEL = "1001"
CARD_ROLE = "5001"
SUB_ROLE = "5002"
ACTOR = ActorRef("fake", "3001")
ADMIN = "3009"


async def _card(tmp_path: Path, name: str, *, live: bool = True, card_role: bool = True,
                sub_role: bool = False) -> tuple:
    """A card in the games community with an optional follow role, and one local subscription in `FAR`'s channel with an
    optional subscription role. Returns (db, card, sub_id)."""
    db = open_test_db(tmp_path / name)

    def make(conn) -> tuple[int, int]:
        card_id = cards.create_card(conn, slug="mc", title="Minecraft", author_id=ADMIN, now=1)
        if live:
            cards.set_state(conn, card_id, "live", 1)
        if card_role:
            cards.set_follow_role(conn, card_id, GUILD, CARD_ROLE)
        sub_id = subscriptions.add(conn, card_id, FAR, CHANNEL)
        if sub_role:
            cards.set_subscription_role(conn, sub_id, SUB_ROLE)
        return card_id, sub_id

    card_id, sub_id = await db.run(make)
    card = await db.run(lambda c: cards.get_by_id(c, card_id))
    return db, card, sub_id


async def _sub_scope(db, card, sub_id: int) -> Scope:
    return await db.run(lambda c: scope_for_sub(c, card, subscriptions.get_by_id(c, sub_id)))


def _deps(db) -> uc_follow.FollowIntentDeps:
    return uc_follow.FollowIntentDeps(db=db)


async def test_the_subscription_role_wins_over_the_card_role(tmp_path: Path) -> None:
    db, card, sub_id = await _card(tmp_path, "scope_wins.db", sub_role=True)
    scope = await _sub_scope(db, card, sub_id)
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=scope)
    assert outcome == Done(detail=uc_follow.FollowIntent(RoleRef("fake", SUB_ROLE), PlaceRef("fake", FAR)))


async def test_the_card_role_serves_a_home_press_with_no_subscription(tmp_path: Path) -> None:
    db, card, _sub_id = await _card(tmp_path, "card_role.db")
    scope = home_scope(card, GUILD)
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=scope)
    assert outcome == Done(detail=uc_follow.FollowIntent(RoleRef("fake", CARD_ROLE), PlaceRef("fake", GUILD)))


async def test_a_subscription_with_no_role_is_refused_and_does_not_use_the_card_role(tmp_path: Path) -> None:
    db, card, sub_id = await _card(tmp_path, "sub_no_role.db", sub_role=False)
    scope = await _sub_scope(db, card, sub_id)
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=scope)
    assert outcome == Refused("no_role")


async def test_a_home_press_with_no_card_role_is_refused(tmp_path: Path) -> None:
    db, card, _sub_id = await _card(tmp_path, "no_role.db", card_role=False)
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=home_scope(card, GUILD))
    assert outcome == Refused("no_role")


async def test_a_press_elsewhere_is_refused(tmp_path: Path) -> None:
    db, card, _sub_id = await _card(tmp_path, "elsewhere.db")
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=ELSEWHERE)
    assert outcome == Refused("elsewhere")


async def test_a_card_that_is_not_live_is_refused(tmp_path: Path) -> None:
    db, card, _sub_id = await _card(tmp_path, "not_live.db", live=False)
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=home_scope(card, GUILD))
    assert outcome == Refused("not_live")


async def test_a_home_press_with_no_games_community_is_refused(tmp_path: Path) -> None:
    db, card, _sub_id = await _card(tmp_path, "no_guild.db")
    outcome = await uc_follow.toggle_follow(_deps(db), actor=ACTOR, card_id=card.id, scope=home_scope(card, None))
    assert outcome == Refused("no_guild")


def test_a_done_carrying_a_follow_intent_stays_equal_and_hashable() -> None:
    intent = uc_follow.FollowIntent(RoleRef("fake", CARD_ROLE), PlaceRef("fake", GUILD))
    assert Done(detail=intent) == Done(detail=uc_follow.FollowIntent(RoleRef("fake", CARD_ROLE), PlaceRef("fake", GUILD)))
    assert hash(Done(detail=intent)) == hash(Done(detail=intent))
    assert Done() == Done() and Done() != Done(detail=intent)
