# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Status wording: the status line for each kind, and the next-action labels and relative times."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from lamppost.ports import PowerAction
from lamppost_fluxer import status_text
from lamppost_fluxer.status_text import next_action_text

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the plain-text branch, which is kept for a future switch back."""
    monkeypatch.setattr(status_text, "USE_TIMESTAMP_MARKUP", False)


# AC4.6: next-action labels.
def test_default_next_action_uses_timestamp_markup() -> None:
    at = NOW + timedelta(minutes=30)
    assert next_action_text(PowerAction(kind="restart", at=at), NOW) == f"Restarts <t:{int(at.timestamp())}:R>"


@pytest.mark.usefixtures("plain_text")
@pytest.mark.parametrize(
    ("kind", "label"),
    [("restart", "Restarts"), ("stop", "Goes to sleep"), ("kill", "Goes to sleep"), ("start", "Wakes up")],
)
def test_next_action_label_per_kind(kind: str, label: str) -> None:
    action = PowerAction(kind=kind, at=NOW + timedelta(minutes=30))
    assert next_action_text(action, NOW) == f"{label} in 30 min"


@pytest.mark.usefixtures("plain_text")
@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        (timedelta(0), "in 1 min"),          # the minutes floor
        (timedelta(seconds=30), "in 1 min"),
        (timedelta(minutes=1), "in 1 min"),
        (timedelta(minutes=2), "in 2 min"),
        (timedelta(minutes=119, seconds=59), "in 119 min"),
        (timedelta(hours=2), "in 2 h"),       # minutes switch to hours at two hours
        (timedelta(hours=5), "in 5 h"),
        (timedelta(hours=23, minutes=59), "in 23 h"),
    ],
)
def test_relative_time_thresholds(delta: timedelta, expected: str) -> None:
    action = PowerAction(kind="stop", at=NOW + delta)
    assert next_action_text(action, NOW) == f"Goes to sleep {expected}"


@pytest.mark.usefixtures("plain_text")
def test_one_day_away_uses_weekday_and_time_in_action_offset() -> None:
    at = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
    assert next_action_text(PowerAction(kind="restart", at=at), NOW) == "Restarts Tue 12:00"


@pytest.mark.usefixtures("plain_text")
def test_three_days_away_uses_offset_of_next_run_at() -> None:
    at = datetime(2026, 11, 5, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    assert next_action_text(PowerAction(kind="start", at=at), NOW) == "Wakes up Thu 13:00"


def test_timestamp_markup_is_relative_under_a_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(status_text, "USE_TIMESTAMP_MARKUP", True)
    at = NOW + timedelta(minutes=30)
    ts = int(at.timestamp())
    assert next_action_text(PowerAction(kind="restart", at=at), NOW) == f"Restarts <t:{ts}:R>"


def test_timestamp_markup_is_full_format_at_one_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(status_text, "USE_TIMESTAMP_MARKUP", True)
    at = NOW + timedelta(days=1)
    ts = int(at.timestamp())
    assert next_action_text(PowerAction(kind="start", at=at), NOW) == f"Wakes up <t:{ts}:f>"


def test_timestamp_markup_just_under_a_day_is_relative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(status_text, "USE_TIMESTAMP_MARKUP", True)
    at = NOW + timedelta(days=1) - timedelta(seconds=1)
    ts = int(at.timestamp())
    assert next_action_text(PowerAction(kind="stop", at=at), NOW) == f"Goes to sleep <t:{ts}:R>"
