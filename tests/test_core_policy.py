# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core policy: admin authorization, the non-admin and press limiters, and the DM backoff, on a stub clock. None of
these imports a chat adapter."""

from __future__ import annotations

from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.policy import NON_ADMIN_LIMIT, NON_ADMIN_WINDOW, Admins, NonAdminLimiter, PressLimiter
from lamppost.ports import ActorRef, Done, Refused
from lamppost.usecases.admin import admin_command

ADMIN = ActorRef("fluxer", "1001")
USER = ActorRef("fluxer", "2001")
OTHER = ActorRef("fluxer", "2002")
ADMINS = Admins(frozenset({ADMIN}))
DM_BACKOFF_SECONDS = 300
USER_WINDOW = 10
CARD_WINDOW = 10
CARD_BURST = 3


class Clock:
    """A stub clock: the test moves `now` by hand."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# AC3.6 admin authorization


def test_admin_command_accepts_an_admin_in_direct_messages():
    assert admin_command(ADMINS, actor=ADMIN, direct=True, is_bot=False) == Done()


def test_admin_command_refuses_a_guild_message_before_anything_else():
    assert admin_command(ADMINS, actor=ADMIN, direct=False, is_bot=False) == Refused("not_direct")


def test_admin_command_refuses_a_bot_before_the_admin_check():
    assert admin_command(ADMINS, actor=ADMIN, direct=True, is_bot=True) == Refused("bot")


def test_admin_command_refuses_a_non_admin():
    assert admin_command(ADMINS, actor=USER, direct=True, is_bot=False) == Refused("not_admin")


def test_admin_command_checks_direct_then_bot_then_admin():
    # A guild bot that is also an admin is refused on the first rule that fails, in that order.
    assert admin_command(ADMINS, actor=ADMIN, direct=False, is_bot=True) == Refused("not_direct")
    assert admin_command(ADMINS, actor=USER, direct=True, is_bot=True) == Refused("bot")


# AC3.6 rate limits: the non-admin limiter


def test_non_admin_limiter_admits_five_and_refuses_the_sixth_inside_the_window():
    clock = Clock()
    limiter = NonAdminLimiter(ADMINS, clock=clock)
    results = [limiter.admit(USER) for _ in range(NON_ADMIN_LIMIT + 1)]
    assert results == [True] * NON_ADMIN_LIMIT + [False]


def test_non_admin_limiter_admits_again_after_the_window():
    clock = Clock()
    limiter = NonAdminLimiter(ADMINS, clock=clock)
    for _ in range(NON_ADMIN_LIMIT):
        assert limiter.admit(USER)
    assert not limiter.admit(USER)
    clock.now += NON_ADMIN_WINDOW
    assert limiter.admit(USER)


def test_non_admin_limiter_counts_each_user_apart():
    clock = Clock()
    limiter = NonAdminLimiter(ADMINS, clock=clock)
    for _ in range(NON_ADMIN_LIMIT):
        limiter.admit(USER)
    assert limiter.admit(OTHER)


def test_non_admin_limiter_never_limits_an_admin():
    clock = Clock()
    limiter = NonAdminLimiter(ADMINS, clock=clock)
    assert all(limiter.admit(ADMIN) for _ in range(NON_ADMIN_LIMIT * 3))


# AC3.6 rate limits: the press limiter


def test_press_limiter_refuses_a_second_press_inside_the_user_window():
    limiter = PressLimiter(user_window=USER_WINDOW, card_window=CARD_WINDOW, card_burst=CARD_BURST)
    assert limiter.refusal(USER, 7, now=1000.0, action="wake") is None
    assert limiter.refusal(USER, 7, now=1000.0 + USER_WINDOW - 1, action="wake") == "user_window"


def test_press_limiter_admits_the_same_user_again_after_the_user_window():
    limiter = PressLimiter(user_window=USER_WINDOW, card_window=CARD_WINDOW, card_burst=CARD_BURST)
    assert limiter.admit(USER, 7, 1000.0, "wake")
    assert limiter.admit(USER, 7, 1000.0 + USER_WINDOW, "wake")


def test_press_limiter_keys_the_user_window_by_action():
    limiter = PressLimiter(user_window=USER_WINDOW, card_window=CARD_WINDOW, card_burst=CARD_BURST)
    assert limiter.admit(USER, 7, 1000.0, "wake")
    assert limiter.admit(USER, 7, 1000.0 + 1, "follow")


def test_press_limiter_refuses_past_the_card_burst_inside_the_card_window():
    limiter = PressLimiter(user_window=USER_WINDOW, card_window=CARD_WINDOW, card_burst=CARD_BURST)
    users = [ActorRef("fluxer", str(2001 + i)) for i in range(CARD_BURST + 1)]
    results = [limiter.refusal(user, 7, now=1000.0 + i, action="wake") for i, user in enumerate(users)]
    assert results == [None] * CARD_BURST + ["card_burst"]


def test_press_limiter_admits_again_once_the_card_window_has_passed():
    limiter = PressLimiter(user_window=USER_WINDOW, card_window=CARD_WINDOW, card_burst=CARD_BURST)
    for i in range(CARD_BURST):
        assert limiter.admit(ActorRef("fluxer", str(2001 + i)), 7, 1000.0, "wake")
    late = ActorRef("fluxer", "2009")
    assert not limiter.admit(late, 7, 1000.0, "wake")
    assert limiter.admit(late, 7, 1000.0 + CARD_WINDOW, "wake")


def test_press_limiter_does_not_let_a_refused_press_move_the_windows():
    limiter = PressLimiter(user_window=USER_WINDOW, card_window=CARD_WINDOW, card_burst=CARD_BURST)
    assert limiter.admit(USER, 7, 1000.0, "wake")
    assert not limiter.admit(USER, 7, 1000.0 + 5, "wake")
    assert limiter.admit(USER, 7, 1000.0 + USER_WINDOW, "wake")


# AC3.6 backoff


def test_dm_backoff_holds_for_the_window_after_a_failure_and_succeeded_clears_it():
    clock = Clock()
    backoff = DmBackoff(DM_BACKOFF_SECONDS, clock=clock)
    assert not backoff.blocked(USER)
    backoff.failed(USER)
    clock.now += DM_BACKOFF_SECONDS - 1
    assert backoff.blocked(USER)
    backoff.succeeded(USER)
    assert not backoff.blocked(USER)


def test_dm_backoff_lifts_when_the_window_has_passed():
    clock = Clock()
    backoff = DmBackoff(DM_BACKOFF_SECONDS, clock=clock)
    backoff.failed(USER)
    clock.now += DM_BACKOFF_SECONDS
    assert not backoff.blocked(USER)
