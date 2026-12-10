-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- foreign-keys: off
-- needs-extra-sets
-- Schema 12 (core): the card, copy and board message ids leave the core tables. lamppost_fluxer's migration 0001, which
-- the runner applies before this one, copied them into fluxer_card_message, fluxer_copy_message and fluxer_board_message.
-- Each table that loses a column is rebuilt with SQLite's 12-step procedure. Foreign keys are off for the whole script,
-- so the child tables keep their references, and the runner checks foreign_key_check before it commits.
CREATE TABLE cards_new (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    description TEXT,
    created_by  TEXT NOT NULL CHECK (created_by <> '' AND created_by NOT GLOB '*[^0-9]*' AND length(created_by) <= 25),
    approved_by TEXT CHECK (approved_by <> '' AND approved_by NOT GLOB '*[^0-9]*' AND length(approved_by) <= 25),
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    slug        TEXT
        CHECK (slug IS NULL OR (length(slug) BETWEEN 1 AND 32 AND slug NOT GLOB '*[^a-z0-9-]*')),
    how_to_join TEXT CHECK (how_to_join IS NULL OR length(how_to_join) BETWEEN 1 AND 1000),
    first_time  TEXT CHECK (first_time IS NULL OR length(first_time) BETWEEN 1 AND 1000),
    sort_order  INTEGER NOT NULL DEFAULT 0 CHECK (sort_order BETWEEN 0 AND 9999),
    show_details TEXT NOT NULL DEFAULT ''
        CHECK (show_details IN ('', 'map', 'version', 'game_mode', 'map,version', 'map,game_mode',
                                'version,game_mode', 'map,version,game_mode')),
    state       TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'live', 'archived'))
) STRICT;
INSERT INTO cards_new (id, title, description, created_by, approved_by, created_at, updated_at, slug, how_to_join,
                       first_time, sort_order, show_details, state)
    SELECT id, title, description, created_by, approved_by, created_at, updated_at, slug, how_to_join,
           first_time, sort_order, show_details, state FROM cards;
DROP TABLE cards;
ALTER TABLE cards_new RENAME TO cards;
CREATE UNIQUE INDEX cards_slug ON cards(slug);

CREATE TABLE card_runtime_new (
    card_id             INTEGER PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
    probe_failing_since INTEGER,
    probe_alert_sent    INTEGER NOT NULL DEFAULT 0 CHECK (probe_alert_sent IN (0, 1))
) STRICT;
INSERT INTO card_runtime_new (card_id, probe_failing_since, probe_alert_sent)
    SELECT card_id, probe_failing_since, probe_alert_sent FROM card_runtime;
DROP TABLE card_runtime;
ALTER TABLE card_runtime_new RENAME TO card_runtime;

-- card_subscription's ids must never be reused (poll_ballots.via_sub_id and rsvp_reaction.via_sub_id keep them with no
-- foreign key). The copy sets the new table's sequence only to its highest copied id, or not at all when empty. So the
-- old sequence is copied across before the old table is dropped, which removes its own sqlite_sequence row.
CREATE TABLE card_subscription_new (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id          INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    guild_id         TEXT NOT NULL CHECK (guild_id <> '' AND guild_id NOT GLOB '*[^0-9]*' AND length(guild_id) <= 25),
    channel_id       TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    paused           INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
    mode             TEXT NOT NULL DEFAULT 'redirect' CHECK (mode IN ('redirect', 'local', 'both')),
    local_channel_id TEXT CHECK (local_channel_id IS NULL OR (local_channel_id <> ''
                                 AND local_channel_id NOT GLOB '*[^0-9]*' AND length(local_channel_id) <= 25)),
    UNIQUE (card_id, channel_id)
) STRICT;
INSERT INTO card_subscription_new (id, card_id, guild_id, channel_id, paused, mode, local_channel_id)
    SELECT id, card_id, guild_id, channel_id, paused, mode, local_channel_id FROM card_subscription;
DELETE FROM sqlite_sequence WHERE name = 'card_subscription_new';
INSERT INTO sqlite_sequence (name, seq) SELECT 'card_subscription_new', seq FROM sqlite_sequence
    WHERE name = 'card_subscription';
DROP TABLE card_subscription;
ALTER TABLE card_subscription_new RENAME TO card_subscription;

DROP TABLE board;
