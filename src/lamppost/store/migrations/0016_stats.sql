-- SPDX-FileCopyrightText: 2026 K. Chen
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Schema 16 (core): player statistics.
CREATE TABLE stat_sample (
    server_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    ts        INTEGER NOT NULL CHECK (ts > 0),
    state     TEXT NOT NULL CHECK (state IN ('up', 'off', 'failed')),
    online    INTEGER CHECK (online IS NULL OR online >= 0),
    max       INTEGER CHECK (max IS NULL OR max >= 0),
    CHECK (CASE state WHEN 'up' THEN online IS NOT NULL WHEN 'off' THEN online = 0 ELSE online IS NULL END),
    CHECK (state = 'up' OR max IS NULL)
) STRICT;
CREATE INDEX stat_sample_server_ts ON stat_sample (server_id, ts);
CREATE INDEX stat_sample_ts ON stat_sample (ts);

CREATE TABLE stat_bucket (
    server_id  INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    start_ts   INTEGER NOT NULL CHECK (start_ts % 900 = 0),
    min        INTEGER NOT NULL CHECK (min >= 0),
    max        INTEGER NOT NULL CHECK (max >= min),
    mean       REAL NOT NULL CHECK (mean >= 0),
    median     REAL NOT NULL CHECK (median >= 0),
    observed_s INTEGER NOT NULL CHECK (observed_s BETWEEN 1 AND 900),
    capacity   INTEGER CHECK (capacity IS NULL OR capacity >= 0),
    PRIMARY KEY (server_id, start_ts)
) STRICT;
CREATE INDEX stat_bucket_start ON stat_bucket (start_ts);

CREATE TABLE stat_sweep (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    watermark_ts INTEGER CHECK (watermark_ts IS NULL OR watermark_ts % 900 = 0)
) STRICT;
INSERT INTO stat_sweep (id, watermark_ts) VALUES (1, NULL);

-- Kept forever. No foreign key: the grid outlives its server (it can be adopted).
CREATE TABLE stat_grid (
    server_id INTEGER NOT NULL,
    weekday   INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    slot      INTEGER NOT NULL CHECK (slot BETWEEN 0 AND 95),
    sum       REAL NOT NULL CHECK (sum >= 0),
    n         INTEGER NOT NULL CHECK (n >= 1),
    PRIMARY KEY (server_id, weekday, slot)
) STRICT;

CREATE TABLE stat_report (
    week_start TEXT PRIMARY KEY CHECK (week_start GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    claimed_at INTEGER NOT NULL,
    done_at    INTEGER
) STRICT;

CREATE TABLE stat_adoption (
    source_server_id INTEGER PRIMARY KEY,
    target_server_id INTEGER NOT NULL CHECK (target_server_id <> source_server_id),
    adopted_at       INTEGER NOT NULL
) STRICT;
