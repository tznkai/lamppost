-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- after-core: 14
-- Fluxer message bindings for what is left in the core: a play-now post's message, a mirror of a home session, poll or
-- play-now post, the message an RSVP reaction was seen on (its origin), a wake request's admin DM and a degraded
-- reaction channel. The core tables still hold these columns and rows until core 15 drops them, so this migration copies
-- them here first. The CHECKs are the core's own.
-- play_now.message_id and mirror_message.message_id are UNIQUE in the core, so each copies once. wake_request_dm has no
-- unique message id, and each admin's DM is its own message, so its rows copy as they are. The origin is keyed like the
-- presence row it belongs to, so it copies once per presence row.
CREATE TABLE fluxer_play_now_message (
    play_now_id INTEGER PRIMARY KEY REFERENCES play_now(id) ON DELETE CASCADE,
    message_id  TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25)
) STRICT;

-- Same columns and CHECKs as the core's mirror_message, so the adapter keeps the rendered hash here.
CREATE TABLE fluxer_mirror_message (
    id           INTEGER PRIMARY KEY,
    sub_id       INTEGER NOT NULL REFERENCES card_subscription(id) ON DELETE CASCADE,
    channel_id   TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    message_id   TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*'
                                             AND length(message_id) <= 25),
    content_hash TEXT CHECK (content_hash IS NULL OR (length(content_hash) = 64
                                                      AND content_hash NOT GLOB '*[^0-9a-f]*')),
    session_id   INTEGER REFERENCES sessions(id) ON DELETE CASCADE,
    poll_id      INTEGER REFERENCES polls(id) ON DELETE CASCADE,
    play_now_id  INTEGER REFERENCES play_now(id) ON DELETE CASCADE,
    CHECK ((session_id IS NOT NULL) + (poll_id IS NOT NULL) + (play_now_id IS NOT NULL) = 1)
) STRICT;
CREATE UNIQUE INDEX fluxer_mirror_session  ON fluxer_mirror_message (session_id, sub_id)  WHERE session_id IS NOT NULL;
CREATE UNIQUE INDEX fluxer_mirror_poll     ON fluxer_mirror_message (poll_id, sub_id)     WHERE poll_id IS NOT NULL;
CREATE UNIQUE INDEX fluxer_mirror_play_now ON fluxer_mirror_message (play_now_id, sub_id) WHERE play_now_id IS NOT NULL;
CREATE INDEX fluxer_mirror_sub ON fluxer_mirror_message (sub_id);

-- The message an RSVP reaction was made on, or last seen on. A row exists only for a presence row with an origin
-- mirror. The key is the presence row's primary key, so deleting the presence row (or its session) cascades here.
-- The foreign key names rsvp_reaction: core 15 renames that table to rsvp_presence, and SQLite rewrites the reference.
CREATE TABLE fluxer_rsvp_origin (
    session_id    INTEGER NOT NULL,
    user_id       TEXT NOT NULL CHECK (user_id <> '' AND user_id NOT GLOB '*[^0-9]*' AND length(user_id) <= 25),
    choice        TEXT NOT NULL CHECK (choice IN ('going', 'maybe', 'no')),
    via_message_id TEXT NOT NULL CHECK (via_message_id <> '' AND via_message_id NOT GLOB '*[^0-9]*'
                                        AND length(via_message_id) <= 25),
    PRIMARY KEY (session_id, user_id, choice),
    FOREIGN KEY (session_id, user_id, choice) REFERENCES rsvp_reaction (session_id, user_id, choice) ON DELETE CASCADE
) STRICT;

-- The DMs sent to admins about a wake request. Same columns and CHECKs as the core's wake_request_dm.
CREATE TABLE fluxer_wake_dm (
    card_id    INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    admin_id   TEXT NOT NULL CHECK (admin_id <> '' AND admin_id NOT GLOB '*[^0-9]*' AND length(admin_id) <= 25),
    kind       TEXT NOT NULL CHECK (kind IN ('request', 'signal')),
    channel_id TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    message_id TEXT NOT NULL CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25),
    opened_at  INTEGER NOT NULL,
    PRIMARY KEY (card_id, admin_id)
) STRICT;

-- Channels where adding a reaction failed. Same columns and CHECKs as the core's reaction_degraded.
CREATE TABLE fluxer_reaction_degraded (
    channel_id    TEXT NOT NULL PRIMARY KEY CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    alerted_at    INTEGER NOT NULL,
    last_retry_at INTEGER NOT NULL
) STRICT;

INSERT INTO fluxer_play_now_message (play_now_id, message_id)
    SELECT id, message_id FROM play_now WHERE message_id IS NOT NULL;
INSERT INTO fluxer_mirror_message (id, sub_id, channel_id, message_id, content_hash, session_id, poll_id, play_now_id)
    SELECT id, sub_id, channel_id, message_id, content_hash, session_id, poll_id, play_now_id FROM mirror_message;
INSERT INTO fluxer_rsvp_origin (session_id, user_id, choice, via_message_id)
    SELECT r.session_id, r.user_id, r.choice, r.via_message_id FROM rsvp_reaction r
    WHERE r.via_message_id IS NOT NULL;
INSERT INTO fluxer_wake_dm (card_id, admin_id, kind, channel_id, message_id, opened_at)
    SELECT card_id, admin_id, kind, channel_id, message_id, opened_at FROM wake_request_dm;
INSERT INTO fluxer_reaction_degraded (channel_id, alerted_at, last_retry_at)
    SELECT channel_id, alerted_at, last_retry_at FROM reaction_degraded;
