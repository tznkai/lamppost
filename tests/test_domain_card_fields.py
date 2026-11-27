# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chat-neutral `manager` and `probe` validators: a known kind splits, an unknown kind or a bad shape is refused
with the field and the rule only, and the ref or host is returned as given for the caller to check."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from lamppost.domain import card_fields as core_fields
from lamppost.domain.cards import CardFieldError

KINDS = ("fake", "dummy")


def refused(call: Callable[[], Any]) -> CardFieldError:
    with pytest.raises(CardFieldError) as info:
        call()
    return info.value


def test_manager_splits_a_known_kind_from_its_ref():
    assert core_fields.manager("fake srv-1", KINDS) == ("fake", "srv-1")


def test_manager_returns_the_ref_unvalidated_even_when_it_has_spaces_and_marks():
    assert core_fields.manager("fake  not/a ref!", KINDS) == ("fake", "not/a ref!")


@pytest.mark.parametrize("value", ["", "fake", "   "])
def test_manager_refuses_a_value_without_both_a_kind_and_a_ref(value: str):
    err = refused(lambda: core_fields.manager(value, KINDS))
    assert (err.field, err.rule) == ("manager", "manager_format")


def test_manager_refuses_an_unknown_kind_and_never_echoes_the_value():
    err = refused(lambda: core_fields.manager("nope srv-1", KINDS))
    assert (err.field, err.rule) == ("manager", "unknown_kind")
    assert "nope" not in str(err) and "srv-1" not in str(err)


def test_probe_splits_a_known_kind_host_and_port():
    assert core_fields.probe("dummy 127.0.0.1 27015", KINDS) == ("dummy", "127.0.0.1", 27015)


def test_probe_returns_a_host_name_as_given():
    assert core_fields.probe("dummy game.invalid 27015", KINDS) == ("dummy", "game.invalid", 27015)


@pytest.mark.parametrize("value", ["", "dummy", "dummy game.invalid", "dummy a b c"])
def test_probe_refuses_a_value_that_is_not_three_parts(value: str):
    err = refused(lambda: core_fields.probe(value, KINDS))
    assert (err.field, err.rule) == ("probe", "probe_format")


def test_probe_refuses_an_unknown_kind_and_never_echoes_the_value():
    err = refused(lambda: core_fields.probe("nope game.invalid 27015", KINDS))
    assert (err.field, err.rule) == ("probe", "unknown_kind")
    assert "nope" not in str(err) and "game.invalid" not in str(err)
