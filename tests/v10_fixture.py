# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A database at schema 10, built the way a v0.5.0 deployment holds it.

Shared by the upgrade-compatibility tests and, later, the migration tests. It holds no tests.
Every id is a small fake (never 15 or more digits).
"""

from __future__ import annotations

import contextlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.migration_util import open_at

V10 = 10
HASH = "a" * 64

GUILD = "4001"              # the games community
COPY_GUILD = "4002"         # a community holding a redirect copy
LOCAL_GUILD = "4003"        # a community holding a both copy
ADMIN = "1001"              # card creator, proposer, poll starter
VOTER = "1002"              # RSVP, ballot
GAMES_CHANNEL = "3001"      # cards and the board
COPY_CHANNEL = "3002"       # redirect copy
BOTH_CHANNEL = "3003"       # both copy's own channel (its mirror host)
LOCAL_CHANNEL = "3004"      # both copy's local channel; the home session and poll
PLAY_NOW_CHANNEL = "3005"   # home play-now post
DM_CHANNEL = "3006"         # admin DM and ballot DM
ROLE = "6001"
FAR_FUTURE = 4102444800     # 2100-01-01 UTC: nothing in the fixture is due


@dataclass(frozen=True)
class V10Rows:
    card_id: int
    card_message_id: str
    board_message_id: str
    copy_message_id: str
    session_message_id: str
    poll_message_id: str
    ballot_message_id: str
    mirror_message_id: str
    play_now_message_id: str
    wake_message_id: str
    poll_mirror_message_id: str
    play_now_mirror_message_id: str
    origin_message_id: str
    session_id: int
    poll_id: int
    sub_id: int
    both_sub_id: int


def seed_v10(path: Path, monkeypatch: pytest.MonkeyPatch) -> V10Rows:
    """Create a schema-10 file with at least one row in every table, and every message id filled.

    The patches that stop the migrations at schema 10 are scoped to this helper. The caller's monkeypatch and
    any patch it set before the call are left as they were.
    """
    open_at(path, monkeypatch, core=V10).close()
    with contextlib.closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys = ON")
        c.execute(
            "INSERT INTO cards (id, title, description, channel_id, message_id, created_by, approved_by, "
            "created_at, updated_at, slug, how_to_join, first_time, sort_order, show_details, state) "
            "VALUES (1, 'Alpha Server', 'A fake card', ?, '5001', ?, ?, 1, 1, 'alpha', 'Join here', 'Be kind', 1, "
            "'map', 'live')",
            (GAMES_CHANNEL, ADMIN, ADMIN),
        )
        c.execute("INSERT INTO cards (id, title, created_by, created_at, updated_at, state) "
                  "VALUES (2, 'Beta Draft', ?, 1, 1, 'draft')", (ADMIN,))
        c.execute("INSERT INTO card_location (card_id, location_text) VALUES (1, 'Fake Town')")
        c.execute("INSERT INTO card_seats (card_id, seats) VALUES (1, 8)")
        c.execute("INSERT INTO card_voice (card_id, slot, guild_id, channel_id, verified) "
                  "VALUES (1, 1, ?, '3007', 0)", (GUILD,))
        c.execute("INSERT INTO card_text_channel (card_id, slot, guild_id, channel_id, verified, suffix) "
                  "VALUES (1, 1, ?, '3008', 0, 'chat')", (GUILD,))
        c.execute("INSERT INTO card_address (card_id, slot, host, port, public) VALUES (1, 1, 'fake.invalid', 7001, 0)")
        c.execute("INSERT INTO card_manager (card_id, kind, ref) VALUES (1, 'pterodactyl', 'fake-ref')")
        c.execute("INSERT INTO card_probe (card_id, kind, host, port) VALUES (1, 'a2s', 'fake.invalid', 7002)")
        c.execute("INSERT INTO card_runtime (card_id, rendered_hash, probe_failing_since, probe_alert_sent) "
                  "VALUES (1, ?, NULL, 0)", (HASH,))
        c.execute("INSERT INTO card_follow_role (card_id, guild_id, role_id) VALUES (1, ?, ?)", (GUILD, ROLE))
        c.execute("INSERT INTO card_play_now_channel (card_id, guild_id, channel_id, verified) "
                  "VALUES (1, ?, ?, 0)", (GUILD, PLAY_NOW_CHANNEL))
        c.execute("INSERT INTO card_interactions_off (card_id) VALUES (2)")
        # Migrations 0004 and 0006 seed these single rows, so they are updated rather than inserted.
        c.execute("UPDATE board SET channel_id = ?, message_id = '5003', content_hash = ? WHERE id = 1",
                  (GAMES_CHANNEL, HASH))
        c.execute("UPDATE interactions SET enabled = 1 WHERE id = 1")
        c.execute("INSERT INTO reaction_degraded (channel_id, alerted_at, last_retry_at) VALUES (?, 1, 1)",
                  (COPY_CHANNEL,))
        c.execute("INSERT INTO families (id, created_at) VALUES (1, 1)")
        c.execute("INSERT INTO family_members (family_id, user_id, relation) VALUES (1, ?, 'parent')", (ADMIN,))
        # Subscriptions: a redirect copy in another community, and a both copy with its own local channel.
        c.execute("INSERT INTO card_subscription (id, card_id, guild_id, channel_id, message_id, content_hash, "
                  "paused, mode) VALUES (1, 1, ?, ?, '5002', ?, 0, 'redirect')", (COPY_GUILD, COPY_CHANNEL, HASH))
        c.execute("INSERT INTO card_subscription (id, card_id, guild_id, channel_id, paused, mode, local_channel_id) "
                  "VALUES (2, 1, ?, ?, 0, 'both', ?)", (LOCAL_GUILD, BOTH_CHANNEL, LOCAL_CHANNEL))
        c.execute("INSERT INTO subscription_follow_role (sub_id, role_id) VALUES (2, '6002')")
        c.execute("INSERT INTO sessions (id, card_id, guild_id, channel_id, message_id, starts_at, ends_at, "
                  "proposer_id, location_text, seats, recurrence, series_id, state, created_at) "
                  "VALUES (1, 1, ?, ?, '5004', ?, ?, ?, 'Fake Town', 4, NULL, NULL, 'upcoming', 1)",
                  (GUILD, LOCAL_CHANNEL, FAR_FUTURE, FAR_FUTURE + 3600, ADMIN))
        c.execute("INSERT INTO rsvp_reaction (session_id, user_id, choice, added_at, seq, implicit) "
                  "VALUES (1, ?, 'going', 1, 1, 0)", (VOTER,))
        c.execute("INSERT INTO rsvps (session_id, user_id, choice, responded_at) VALUES (1, ?, 'going', 1)", (VOTER,))
        # The voter's going came through the both copy's session mirror, and its origin is that mirror's message.
        c.execute("UPDATE rsvp_reaction SET via_sub_id = 2, via_message_id = '5007' WHERE session_id = 1 AND user_id = ?",
                  (VOTER,))
        c.execute("INSERT INTO mirror_message (id, sub_id, channel_id, message_id, content_hash, session_id) "
                  "VALUES (1, 2, ?, '5007', ?, 1)", (BOTH_CHANNEL, HASH))
        c.execute("INSERT INTO polls (id, card_id, guild_id, channel_id, message_id, starter_id, kind, state, "
                  "created_at, closes_at, ballot_size) "
                  "VALUES (1, 1, ?, ?, '5005', ?, 'approval', 'open', 1, ?, 6)",
                  (GUILD, LOCAL_CHANNEL, ADMIN, FAR_FUTURE))
        c.execute("INSERT INTO poll_options (id, poll_id, position, starts_at, origin) "
                  "VALUES (1, 1, 0, ?, 'offered')", (FAR_FUTURE + 7200,))
        c.execute("INSERT INTO poll_ballots (poll_id, user_id, dm_channel_id, dm_message_id, answered) "
                  "VALUES (1, ?, ?, '5006', 1)", (VOTER, DM_CHANNEL))
        c.execute("INSERT INTO poll_votes (poll_id, user_id, option_id, rank) VALUES (1, ?, 1, NULL)", (VOTER,))
        c.execute("INSERT INTO play_now (id, card_id, guild_id, channel_id, message_id, presser_id, offers_wake, "
                  "state, created_at, expires_at) VALUES (1, 1, ?, ?, '5008', ?, 0, 'live', 1, ?)",
                  (GUILD, PLAY_NOW_CHANNEL, VOTER, FAR_FUTURE))
        c.execute("INSERT INTO mirror_message (id, sub_id, channel_id, message_id, poll_id) "
                  "VALUES (2, 2, ?, '5010', 1)", (BOTH_CHANNEL,))
        c.execute("INSERT INTO mirror_message (id, sub_id, channel_id, message_id, play_now_id) "
                  "VALUES (3, 2, ?, '5011', 1)", (BOTH_CHANNEL,))
        c.execute("INSERT INTO requests (id, kind, card_id, requester_id, status, created_at) "
                  "VALUES (1, 'wake', 1, ?, 'open', 1)", (VOTER,))
        c.execute("INSERT INTO wake_request_dm (card_id, admin_id, kind, channel_id, message_id, opened_at) "
                  "VALUES (1, ?, 'request', ?, '5009', 1)", (ADMIN, DM_CHANNEL))
        c.commit()
        version = c.execute("PRAGMA user_version").fetchone()[0]
    assert version == V10, version
    return V10Rows(
        card_id=1, card_message_id="5001", board_message_id="5003", copy_message_id="5002",
        session_message_id="5004", poll_message_id="5005", ballot_message_id="5006",
        mirror_message_id="5007", play_now_message_id="5008", wake_message_id="5009",
        poll_mirror_message_id="5010", play_now_mirror_message_id="5011", origin_message_id="5007",
        session_id=1, poll_id=1, sub_id=1, both_sub_id=2,
    )
