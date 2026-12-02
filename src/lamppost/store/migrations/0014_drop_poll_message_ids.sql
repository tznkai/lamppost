-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- foreign-keys: off
-- needs-extra-sets
-- Schema 14 (core): the poll message id and the ballot DM ids leave the core tables. lamppost_fluxer's migration 0003,
-- which the runner applies before this one, copied them into fluxer_poll_message and fluxer_ballot_message.
-- polls and poll_ballots are rebuilt with SQLite's 12-step procedure. Foreign keys are off for the whole script, so the
-- rows that reference them (poll_options, poll_ballots, poll_votes, mirror_message and polls.parent_poll_id) keep their
-- references, and the runner checks foreign_key_check before it commits. Neither table is AUTOINCREMENT, so there is no
-- sqlite_sequence row to carry. The indexes are created after the rename, because the old tables' indexes go with them.
CREATE TABLE polls_new (
    id                  INTEGER PRIMARY KEY,
    card_id             INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    guild_id            TEXT NOT NULL CHECK (guild_id <> '' AND guild_id NOT GLOB '*[^0-9]*' AND length(guild_id) <= 25),
    channel_id          TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    starter_id          TEXT NOT NULL CHECK (starter_id <> '' AND starter_id NOT GLOB '*[^0-9]*' AND length(starter_id) <= 25),
    kind                TEXT NOT NULL CHECK (kind IN ('approval', 'runoff')),
    parent_poll_id      INTEGER REFERENCES polls(id) ON DELETE SET NULL,
    state               TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed')),
    created_at          INTEGER NOT NULL,
    closes_at           INTEGER NOT NULL,
    closed_at           INTEGER,
    ballot_size         INTEGER NOT NULL CHECK (ballot_size BETWEEN 1 AND 20),
    pending_ballot_size INTEGER CHECK (pending_ballot_size IS NULL OR pending_ballot_size BETWEEN 1 AND 20),
    sorted_at           INTEGER,
    outcome             TEXT CHECK (outcome IS NULL OR outcome IN ('winner', 'none', 'removed')),
    winner_option_id    INTEGER,
    session_id          INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    scope_sub_id        INTEGER REFERENCES card_subscription(id) ON DELETE RESTRICT,
    CHECK (closes_at > created_at),
    CHECK ((state = 'open') = (closed_at IS NULL)),
    CHECK ((state = 'open') = (outcome IS NULL)),
    CHECK ((outcome IS 'winner') = (winner_option_id IS NOT NULL)),
    CHECK (session_id IS NULL OR outcome IS 'winner'),
    CHECK ((kind = 'runoff') = (parent_poll_id IS NOT NULL) OR parent_poll_id IS NULL)
) STRICT;
INSERT INTO polls_new (id, card_id, guild_id, channel_id, starter_id, kind, parent_poll_id, state, created_at, closes_at,
                       closed_at, ballot_size, pending_ballot_size, sorted_at, outcome, winner_option_id, session_id,
                       scope_sub_id)
    SELECT id, card_id, guild_id, channel_id, starter_id, kind, parent_poll_id, state, created_at, closes_at, closed_at,
           ballot_size, pending_ballot_size, sorted_at, outcome, winner_option_id, session_id, scope_sub_id
    FROM polls;
DROP TABLE polls;
ALTER TABLE polls_new RENAME TO polls;
CREATE UNIQUE INDEX polls_open_once ON polls (card_id, ifnull(scope_sub_id, 0)) WHERE state = 'open';
CREATE INDEX polls_state_closes ON polls (state, closes_at);
CREATE INDEX polls_parent ON polls (parent_poll_id);
CREATE INDEX polls_scope ON polls (scope_sub_id) WHERE scope_sub_id IS NOT NULL;

CREATE TABLE poll_ballots_new (
    poll_id       INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
    user_id       TEXT NOT NULL CHECK (user_id <> '' AND user_id NOT GLOB '*[^0-9]*' AND length(user_id) <= 25),
    dm_failed     INTEGER NOT NULL DEFAULT 0 CHECK (dm_failed IN (0, 1)),
    answered      INTEGER NOT NULL DEFAULT 0 CHECK (answered IN (0, 1)),
    reminded      INTEGER NOT NULL DEFAULT 0 CHECK (reminded IN (0, 1)),
    via_sub_id    INTEGER CHECK (via_sub_id IS NULL OR via_sub_id > 0),
    PRIMARY KEY (poll_id, user_id)
) STRICT;
INSERT INTO poll_ballots_new (poll_id, user_id, dm_failed, answered, reminded, via_sub_id)
    SELECT poll_id, user_id, dm_failed, answered, reminded, via_sub_id FROM poll_ballots;
DROP TABLE poll_ballots;
ALTER TABLE poll_ballots_new RENAME TO poll_ballots;
CREATE INDEX poll_ballots_user ON poll_ballots (user_id);
