-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- after-core: 13
-- Fluxer message bindings: where a poll's message and each ballot's DM live. The core polls and poll_ballots tables still
-- hold these columns until core 14 drops them, so this migration copies them here first. The CHECKs are the core's own.
-- A poll's message id is UNIQUE in the core (polls_message), so each poll copies once. A ballot's DM message id has no
-- unique index in the core, so a DM id that several ballots share is copied once, from the lowest (poll_id, user_id).
CREATE TABLE fluxer_poll_message (
    poll_id    INTEGER PRIMARY KEY REFERENCES polls(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25)
) STRICT;
CREATE TABLE fluxer_ballot_message (
    poll_id       INTEGER NOT NULL,
    user_id       TEXT NOT NULL CHECK (user_id <> '' AND user_id NOT GLOB '*[^0-9]*' AND length(user_id) <= 25),
    dm_channel_id TEXT NOT NULL CHECK (dm_channel_id <> '' AND dm_channel_id NOT GLOB '*[^0-9]*' AND length(dm_channel_id) <= 25),
    dm_message_id TEXT NOT NULL CHECK (dm_message_id <> '' AND dm_message_id NOT GLOB '*[^0-9]*' AND length(dm_message_id) <= 25),
    PRIMARY KEY (poll_id, user_id),
    FOREIGN KEY (poll_id, user_id) REFERENCES poll_ballots (poll_id, user_id) ON DELETE CASCADE
) STRICT;
INSERT INTO fluxer_poll_message (poll_id, message_id)
    SELECT id, message_id FROM polls WHERE message_id IS NOT NULL;
INSERT INTO fluxer_ballot_message (poll_id, user_id, dm_channel_id, dm_message_id)
    SELECT b.poll_id, b.user_id, b.dm_channel_id, b.dm_message_id FROM poll_ballots b
    WHERE b.dm_channel_id IS NOT NULL AND b.dm_message_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM poll_ballots o WHERE o.dm_message_id = b.dm_message_id
                      AND (o.poll_id, o.user_id) < (b.poll_id, b.user_id));
