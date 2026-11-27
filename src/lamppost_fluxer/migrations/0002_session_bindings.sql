-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- after-core: 12
-- Fluxer message bindings: where a session's message lives. The core sessions table still holds message_id until core 13
-- drops it, so this migration copies it here first. A provisional row is never stored, so '0' should not occur; it is
-- skipped anyway. The unique index on sessions (message_id) already keeps one row per message, but the copy keeps the
-- lowest session id for each message, as migration 0001 does, so a repeated id cannot fail it.
CREATE TABLE fluxer_session_message (
    session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    message_id TEXT NOT NULL UNIQUE CHECK (message_id <> '' AND message_id NOT GLOB '*[^0-9]*' AND length(message_id) <= 25)
) STRICT;
INSERT INTO fluxer_session_message (session_id, message_id)
    SELECT s.id, s.message_id FROM sessions s
    WHERE s.message_id IS NOT NULL AND s.message_id <> '0'
      AND s.id = (SELECT MIN(t.id) FROM sessions t WHERE t.message_id = s.message_id AND t.message_id <> '0');
