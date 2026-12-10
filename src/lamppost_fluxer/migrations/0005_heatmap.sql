-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- The weekly heatmap output. fluxer_heatmap keeps the latest PNG of each card, so a reposted card carries it.
-- fluxer_heatmap_fallback holds the one fallback image message of each surface: sub_id 0 is the card's home message,
-- and any other value is the card_subscription.id of a copy. sub_id has no foreign key, because 0 is not a row, so
-- the store deletes these rows itself when a surface is retired. The CHECKs match the other Fluxer binding tables.
-- Untagged: this migration runs after the last core version, which is the latest core migration.
CREATE TABLE fluxer_heatmap (
    card_id    INTEGER PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
    week_start TEXT NOT NULL,
    png        BLOB NOT NULL CHECK (length(png) BETWEEN 8 AND 8388608)
) STRICT;

CREATE TABLE fluxer_heatmap_fallback (
    card_id    INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    sub_id     INTEGER NOT NULL DEFAULT 0,
    channel_id TEXT NOT NULL CHECK (channel_id <> '' AND channel_id NOT GLOB '*[^0-9]*' AND length(channel_id) <= 25),
    message_id TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25),
    PRIMARY KEY (card_id, sub_id)
) STRICT;
