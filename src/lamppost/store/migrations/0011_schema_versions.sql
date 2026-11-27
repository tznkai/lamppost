-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Schema 11 (core): per-component schema versions. Seeded core=10; the runner records core=11 in the same transaction.
CREATE TABLE schema_versions (
    component TEXT PRIMARY KEY CHECK (component GLOB '[a-z]*' AND component NOT GLOB '*[^a-z0-9_]*'),
    version   INTEGER NOT NULL CHECK (version >= 1)
) STRICT;
INSERT INTO schema_versions (component, version) VALUES ('core', 10);
