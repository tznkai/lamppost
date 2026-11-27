# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The chat-neutral port value types: they are hashable where the core may keep them in a set."""

from __future__ import annotations

from lamppost.ports import Notice


def test_a_notice_is_hashable_with_its_default_counts():
    assert hash(Notice("probe_alert", card_id=1)) == hash(Notice("probe_alert", card_id=1))


def test_two_notices_differing_only_in_counts_are_unequal_but_both_hashable():
    plain = Notice("probe_alert", card_id=1)
    counted = Notice("probe_alert", card_id=1, counts={"n": 3})
    assert plain != counted
    assert len({plain, counted}) == 2
