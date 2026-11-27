-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- after-core: 11
-- Fluxer message bindings: where the bot's card, copy and board messages live. The core tables still hold these
-- columns until core 12 drops them, so this migration copies them here first. The CHECKs are the core's own.
CREATE TABLE fluxer_card_message (
    card_id       INTEGER PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
    channel_id    TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    message_id    TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25),
    rendered_hash TEXT CHECK (rendered_hash IS NULL OR (length(rendered_hash) = 64 AND rendered_hash NOT GLOB '*[^0-9a-f]*'))
) STRICT;
CREATE TABLE fluxer_copy_message (
    sub_id       INTEGER PRIMARY KEY REFERENCES card_subscription(id) ON DELETE CASCADE,
    message_id   TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25),
    content_hash TEXT CHECK (content_hash IS NULL OR (length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'))
) STRICT;
CREATE TABLE fluxer_board_message (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    channel_id   TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    message_id   TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25),
    content_hash TEXT CHECK (content_hash IS NULL OR (length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'))
) STRICT;
INSERT INTO fluxer_card_message (card_id, channel_id, message_id, rendered_hash)
    SELECT c.id, c.channel_id, c.message_id, r.rendered_hash FROM cards c LEFT JOIN card_runtime r ON r.card_id = c.id
    WHERE c.message_id IS NOT NULL;
INSERT INTO fluxer_copy_message (sub_id, message_id, content_hash)
    SELECT id, message_id, content_hash FROM card_subscription WHERE message_id IS NOT NULL;
INSERT INTO fluxer_board_message (id, channel_id, message_id, content_hash)
    SELECT 1, channel_id, message_id, content_hash FROM board WHERE message_id IS NOT NULL;
