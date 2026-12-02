-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- foreign-keys: off
-- needs-extra-sets
-- Schema 15 (core): the play-now message id, the RSVP origin's message id and the mirror, wake DM and degraded-channel
-- tables leave the core. lamppost_fluxer's migration 0004, which the runner applies before this one, copied them into
-- fluxer_play_now_message, fluxer_mirror_message, fluxer_rsvp_origin, fluxer_wake_dm and fluxer_reaction_degraded.
-- play_now and rsvp_reaction are rebuilt with SQLite's 12-step procedure. rsvp_reaction is renamed rsvp_presence: it is
-- the presence table, and the rename rewrites fluxer_rsvp_origin's foreign key to the new name. Foreign keys are off for
-- the whole script, so DROP TABLE rsvp_reaction does not cascade into fluxer_rsvp_origin, and the runner checks
-- foreign_key_check before it commits. Neither table is AUTOINCREMENT, so there is no sqlite_sequence row to carry.
DROP TABLE mirror_message;
DROP TABLE wake_request_dm;
DROP TABLE reaction_degraded;

CREATE TABLE play_now_new (
    id          INTEGER PRIMARY KEY,
    card_id     INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    guild_id    TEXT NOT NULL CHECK (guild_id <> '' AND guild_id NOT GLOB '*[^0-9]*' AND length(guild_id) <= 25),
    channel_id  TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    presser_id  TEXT NOT NULL CHECK (presser_id <> '' AND presser_id NOT GLOB '*[^0-9]*' AND length(presser_id) <= 25),
    offers_wake INTEGER NOT NULL CHECK (offers_wake IN (0, 1)),
    state       TEXT NOT NULL CHECK (state IN ('live', 'expired')),
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL CHECK (expires_at >= created_at),
    scope_sub_id INTEGER REFERENCES card_subscription(id) ON DELETE RESTRICT
) STRICT;
INSERT INTO play_now_new (id, card_id, guild_id, channel_id, presser_id, offers_wake, state, created_at, expires_at,
                          scope_sub_id)
    SELECT id, card_id, guild_id, channel_id, presser_id, offers_wake, state, created_at, expires_at, scope_sub_id
    FROM play_now;
DROP TABLE play_now;
ALTER TABLE play_now_new RENAME TO play_now;
CREATE INDEX play_now_card ON play_now (card_id, created_at);
CREATE INDEX play_now_scope ON play_now (scope_sub_id) WHERE scope_sub_id IS NOT NULL;

CREATE TABLE rsvp_tmp (
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL CHECK (user_id <> '' AND user_id NOT GLOB '*[^0-9]*' AND length(user_id) <= 25),
    choice     TEXT NOT NULL CHECK (choice IN ('going', 'maybe', 'no')),
    added_at   INTEGER NOT NULL,
    seq        INTEGER NOT NULL CHECK (seq > 0),
    implicit   INTEGER NOT NULL DEFAULT 0 CHECK (implicit IN (0, 1)),
    via_sub_id INTEGER CHECK (via_sub_id IS NULL OR via_sub_id > 0),
    PRIMARY KEY (session_id, user_id, choice)
) STRICT;
INSERT INTO rsvp_tmp (session_id, user_id, choice, added_at, seq, implicit, via_sub_id)
    SELECT session_id, user_id, choice, added_at, seq, implicit, via_sub_id FROM rsvp_reaction;
DROP TABLE rsvp_reaction;
ALTER TABLE rsvp_tmp RENAME TO rsvp_reaction;
ALTER TABLE rsvp_reaction RENAME TO rsvp_presence;
CREATE UNIQUE INDEX rsvp_presence_seq ON rsvp_presence (session_id, seq);
