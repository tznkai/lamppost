# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared environment parsers. Every error names its variable and never echoes the value."""

import pytest

from lamppost.config_parse import POSITIVE_INT, ConfigParseError, log_level, opt, positive_int, zone

SECRET = "SENTINEL-VALUE-4c1e"


def test_opt_strips_and_treats_blank_as_unset():
    assert opt({"A": "  x  "}, "A") == "x"
    assert opt({"A": "   "}, "A") is None
    assert opt({}, "A") is None


def test_opt_strips_only_ascii_whitespace_so_a_control_character_is_a_value():
    # \x1c (file separator) is whitespace to str.strip(), but not ASCII whitespace: it is a value, not an unset one.
    assert opt({"A": "\x1c"}, "A") == "\x1c"
    assert opt({"A": " \x1cx\x1c "}, "A") == "\x1cx\x1c"
    assert opt({"A": "\u00a0"}, "A") == "\u00a0"
    assert opt({"A": "\t\r\n\f\v "}, "A") is None


def test_positive_int_reads_the_default_and_the_value():
    assert positive_int({}, "N", "60") == 60
    assert positive_int({"N": "7"}, "N", "60") == 7
    assert POSITIVE_INT.fullmatch("1000000000")


@pytest.mark.parametrize("raw", ["0", "-1", "abc", "1.5", "0x10", "00", "10000000000", SECRET])
def test_positive_int_refuses_and_names_the_variable_only(raw):
    with pytest.raises(ConfigParseError) as info:
        positive_int({"N": raw}, "N", "60")
    assert str(info.value) == "N must be a positive integer"


def test_zone_reads_an_iana_name():
    assert zone({"Z": "America/New_York"}, "Z").key == "America/New_York"


def test_zone_is_required():
    with pytest.raises(ConfigParseError) as info:
        zone({}, "Z")
    assert str(info.value) == "Z is required"


@pytest.mark.parametrize("raw", [SECRET, "Not/AZone"])
def test_zone_refuses_and_never_echoes_the_value(raw):
    with pytest.raises(ConfigParseError) as info:
        zone({"Z": raw}, "Z")
    assert str(info.value) == "Z must be an IANA time zone name"
    assert SECRET not in str(info.value)


def test_log_level_defaults_to_info_and_is_upper_cased():
    assert log_level({}) == "INFO"
    assert log_level({"LOG_LEVEL": "debug"}) == "DEBUG"


def test_log_level_refuses_an_unknown_level_without_echoing_it():
    with pytest.raises(ConfigParseError) as info:
        log_level({"LOG_LEVEL": SECRET})
    assert str(info.value) == "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL"
    assert SECRET not in str(info.value)
