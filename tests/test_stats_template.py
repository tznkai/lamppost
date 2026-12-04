# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Heatmap block template: grammar, the rule names of its errors, and the canonical form. Pure."""

import pytest

from lamppost.stats.template import SLOTS, Block, TemplateError, format_template, parse_template


def test_the_default_template_gives_thirty_nine_blocks_in_order():
    blocks = parse_template("02:00,08:00,15:00-24:00/15m")
    expected = [Block(0, 8), Block(8, 32), Block(32, 60)] + [Block(s, s + 1) for s in range(60, 96)]
    assert blocks == tuple(expected)
    assert len(blocks) == 3 + 36
    assert SLOTS == 96


def test_an_empty_template_is_one_block_for_the_whole_day():
    assert parse_template("") == (Block(0, 96),)
    assert parse_template("   ") == (Block(0, 96),)


def test_whitespace_around_entries_is_ignored():
    assert parse_template(" 02:00 ,  08:00 ") == parse_template("02:00,08:00")


def test_a_range_ending_at_0900_adds_its_boundaries_up_to_the_end():
    assert parse_template("06:00-09:00/60m") == (
        Block(0, 24), Block(24, 28), Block(28, 32), Block(32, 36), Block(36, 96),
    )


def test_a_range_may_start_at_midnight_and_gives_hourly_blocks():
    assert parse_template("00:00-24:00/60m") == tuple(Block(4 * hour, 4 * hour + 4) for hour in range(24))


def test_a_range_starting_at_midnight_adds_only_its_boundaries_after_midnight():
    assert parse_template("00:00-06:00/60m,12:00") == (
        Block(0, 4), Block(4, 8), Block(8, 12), Block(12, 16), Block(16, 20), Block(20, 24),
        Block(24, 48), Block(48, 96),
    )


@pytest.mark.parametrize(("text", "rule"), [
    ("2:00", "malformed"),
    ("abc", "malformed"),
    ("24:00", "malformed"),
    ("08:00,,15:00", "malformed"),
    ("02:10", "off_quarter_hour"),
    ("15:00-16:10/15m", "off_quarter_hour"),
    ("08:00,02:00", "not_increasing"),
    ("08:00,08:00", "not_increasing"),
    ("00:00", "not_increasing"),
    ("15:00-15:00/15m", "not_increasing"),
    ("15:00-24:00/20m", "bad_step"),
    ("15:00-16:00/45m", "bad_step"),
    ("15:00-16:00/0m", "bad_step"),
])
def test_bad_templates_raise_the_named_rule(text, rule):
    with pytest.raises(TemplateError) as raised:
        parse_template(text)
    assert raised.value.rule == rule


@pytest.mark.parametrize("text", [
    "02:00,08:00,15:00-24:00/15m",
    "08:00",
    "00:15,12:00",
    "06:00-10:00/60m",
    "00:00-24:00/60m",
    "00:00-06:00/60m,12:00",
    "00:00-02:00/15m",
    "",
])
def test_format_round_trips_to_the_same_blocks(text):
    blocks = parse_template(text)
    assert parse_template(format_template(blocks)) == blocks


def test_format_collapses_three_or_more_equal_blocks_into_a_range():
    assert format_template(parse_template("02:00,08:00,15:00-24:00/15m")) == "02:00,08:00,15:00-24:00/15m"


def test_the_default_template_text_round_trips_identically():
    text = "02:00,08:00,15:00-24:00/15m"
    assert format_template(parse_template(text)) == text


def test_format_writes_a_run_from_midnight_as_a_range_from_0000():
    assert format_template(parse_template("00:00-24:00/60m")) == "00:00-24:00/60m"
    assert format_template(parse_template("00:00-06:00/60m,12:00")) == "00:00-05:00/60m,06:00,12:00"


def test_format_never_writes_a_plain_midnight_entry():
    assert format_template(parse_template("00:15,12:00")) == "00:15,12:00"
    assert format_template(parse_template("00:00-01:00/60m")) == "01:00"


def test_format_writes_a_run_shorter_than_three_as_plain_boundaries():
    assert format_template(parse_template("06:00-08:00/60m")) == "06:00,07:00,08:00"


@pytest.mark.parametrize("text", [
    "\u0660\u0668:00",                    # Arabic-Indic digits in a boundary
    "08:00,\u0661\u0665:00",              # ... in a later entry
    "\u0660\u0668:00-\u0661\u0665:00/15m",  # ... in a range
    "00:00-02:00/\u0661\u0665m",          # ... in a range step
])
def test_non_ascii_decimal_digits_are_refused_as_malformed(text):
    with pytest.raises(TemplateError) as raised:
        parse_template(text)
    assert raised.value.rule == "malformed"


@pytest.mark.parametrize("text", [
    "\u001c08:00",       # FS: str.strip() removes it, JS trim() does not
    "08:00\u001d",
    "08:00,\u001f15:00",
    "08:00\u0085",       # NEL, the same split
    "\u001c",            # a whitespace-only template is not empty
    "\u00a008:00",      # NBSP: JS trim() strips it, so the two sides would part
    "08:00\ufeff",      # BOM
    "\u2028",           # LINE SEPARATOR, a whitespace-only template
])
def test_only_ascii_whitespace_is_stripped_around_entries(text):
    with pytest.raises(TemplateError) as raised:
        parse_template(text)
    assert raised.value.rule == "malformed"


def test_ascii_whitespace_around_entries_still_parses():
    assert parse_template("\t08:00\r\n,\f15:00\v") == parse_template("08:00,15:00")
