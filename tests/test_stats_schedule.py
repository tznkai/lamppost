# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The weekly report schedule: parsing, DST handling and the local week. Pure."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from lamppost.stats.schedule import WeeklyAt, current_week, parse_weekly_at, scheduled_instant

NY = ZoneInfo("America/New_York")


def test_a_lowercase_day_and_hhmm_parse():
    assert parse_weekly_at("mon 09:00") == WeeklyAt(0, time(9, 0))


@pytest.mark.parametrize("text", ["MONDAY 9", "FUNDAY 09:00", "MON 9:00", "", "09:00"])
def test_malformed_weekly_text_raises_value_error(text):
    with pytest.raises(ValueError):
        parse_weekly_at(text)


def test_a_spring_forward_gap_moves_to_the_first_valid_wall_time():
    # Sunday 2026-03-08 02:30 does not exist in New York; the report lands at 03:00 EDT.
    instant = scheduled_instant(date(2026, 3, 2), WeeklyAt(6, time(2, 30)), NY)
    assert instant == datetime(2026, 3, 8, 3, 0, tzinfo=NY).timestamp()


def test_a_fall_back_fold_takes_the_first_occurrence():
    # Sunday 2026-11-01 01:30 happens twice in New York; the first one is EDT.
    instant = scheduled_instant(date(2026, 10, 26), WeeklyAt(6, time(1, 30)), NY)
    assert instant == datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0).timestamp()


def test_current_week_is_the_local_monday_and_its_scheduled_instant():
    spec = WeeklyAt(0, time(9, 0))
    now = datetime(2026, 11, 30, 12, 0, tzinfo=NY).timestamp()    # a Monday, after 09:00
    week_start, at = current_week(int(now), spec, NY)
    assert week_start == "2026-11-30"
    assert at == datetime(2026, 11, 30, 9, 0, tzinfo=NY).timestamp()


def test_current_week_before_the_run_still_names_this_week():
    spec = WeeklyAt(0, time(9, 0))
    now = datetime(2026, 11, 30, 8, 59, tzinfo=NY).timestamp()
    week_start, at = current_week(int(now), spec, NY)
    assert week_start == "2026-11-30"
    assert at > now


def test_a_sunday_night_belongs_to_the_week_that_began_on_the_monday_before():
    spec = WeeklyAt(0, time(9, 0))
    now = datetime(2026, 12, 6, 23, 30, tzinfo=NY).timestamp()    # Sunday
    assert current_week(int(now), spec, NY)[0] == "2026-11-30"


@pytest.mark.parametrize("text", [
    "MON \u0660\u0669:00",     # Arabic-Indic digits in the hour
    "MON 09:\u0660\u0660",     # ... in the minute
    "\u0660\u0669",            # not even a day
])
def test_non_ascii_decimal_digits_are_refused(text):
    with pytest.raises(ValueError, match="malformed"):
        parse_weekly_at(text)


@pytest.mark.parametrize("text", ["\u001cMON 09:00", "MON 09:00\u001f", "MON 09:00\u0085", "\u0085"])
def test_only_ascii_whitespace_is_stripped(text):
    with pytest.raises(ValueError, match="malformed"):
        parse_weekly_at(text)


def test_ascii_whitespace_around_the_spec_is_stripped():
    assert parse_weekly_at("\t mon 09:00 \r\n") == WeeklyAt(0, time(9, 0))
