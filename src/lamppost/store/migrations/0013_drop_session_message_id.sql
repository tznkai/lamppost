-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- foreign-keys: off
-- needs-extra-sets
-- Schema 13 (core): the session message id leaves the core sessions table. lamppost_fluxer's migration 0002, which the
-- runner applies before this one, copied it into fluxer_session_message. sessions is rebuilt with SQLite's 12-step
-- procedure, and the runner checks foreign_key_check before it commits, so rsvps, rsvp_reaction, mirror_message and
-- polls.session_id must still point at valid rows.
-- sessions uses a plain INTEGER PRIMARY KEY (no AUTOINCREMENT), so there is no sqlite_sequence row to carry.
CREATE TABLE sessions_new (
    id            INTEGER PRIMARY KEY,
    card_id       INTEGER NOT NULL REFERENCES cards(id) ON DELETE RESTRICT,
    guild_id      TEXT NOT NULL CHECK (guild_id <> '' AND guild_id NOT GLOB '*[^0-9]*' AND length(guild_id) <= 25),
    channel_id    TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    starts_at     INTEGER NOT NULL,
    ends_at       INTEGER NOT NULL,
    proposer_id   TEXT NOT NULL CHECK (proposer_id <> '' AND proposer_id NOT GLOB '*[^0-9]*' AND length(proposer_id) <= 25),
    location_text TEXT CHECK (location_text IS NULL OR length(location_text) BETWEEN 1 AND 200),
    seats         INTEGER CHECK (seats IS NULL OR seats BETWEEN 1 AND 999),
    recurrence    TEXT CHECK (recurrence IS NULL OR recurrence = 'weekly'),
    series_id     INTEGER,
    next_posted   INTEGER NOT NULL DEFAULT 0 CHECK (next_posted IN (0, 1)),
    state         TEXT NOT NULL DEFAULT 'upcoming' CHECK (state IN ('upcoming', 'ended', 'cancelled')),
    closed_at     INTEGER,
    moved         INTEGER NOT NULL DEFAULT 0 CHECK (moved IN (0, 1)),
    headsup_sent  INTEGER NOT NULL DEFAULT 0 CHECK (headsup_sent IN (0, 1)),
    created_at    INTEGER NOT NULL,
    scope_sub_id  INTEGER REFERENCES card_subscription(id) ON DELETE RESTRICT,
    CHECK (ends_at > starts_at),
    CHECK ((state = 'upcoming') = (closed_at IS NULL))
) STRICT;
INSERT INTO sessions_new (id, card_id, guild_id, channel_id, starts_at, ends_at, proposer_id, location_text, seats,
                          recurrence, series_id, next_posted, state, closed_at, moved, headsup_sent, created_at,
                          scope_sub_id)
    SELECT id, card_id, guild_id, channel_id, starts_at, ends_at, proposer_id, location_text, seats,
           recurrence, series_id, next_posted, state, closed_at, moved, headsup_sent, created_at, scope_sub_id
    FROM sessions;
DROP TABLE sessions;
ALTER TABLE sessions_new RENAME TO sessions;
CREATE INDEX sessions_card_state ON sessions (card_id, state, starts_at);
CREATE INDEX sessions_series ON sessions (series_id);
CREATE INDEX sessions_scope ON sessions (scope_sub_id) WHERE scope_sub_id IS NOT NULL;
