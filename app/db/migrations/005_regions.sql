-- Multi-region support. Existing data is Palanga, so every existing row becomes 'palanga'.

-- Area versions are per region; "default" now means the current area of ONE region.
ALTER TABLE areas ADD COLUMN region TEXT NOT NULL DEFAULT 'palanga';
CREATE INDEX idx_areas_region ON areas (region, is_default);

-- The city/area a listing belongs to (NULL = could not be placed: stored, never shown).
ALTER TABLE listings ADD COLUMN region TEXT;
UPDATE listings SET region = 'palanga';
CREATE INDEX idx_listings_region ON listings (region, in_polygon);

-- Per-(source, region) rows of a run; NULL for region-agnostic sources (one national crawl).
ALTER TABLE run_sources ADD COLUMN region TEXT;
-- v1 history: every source but the national ntpulsas crawl scraped Palanga.
UPDATE run_sources SET region = 'palanga' WHERE source != 'ntpulsas';

-- A region is active (scraped daily) once chosen for the first time, until switched off.
CREATE TABLE regions (
    key           TEXT PRIMARY KEY,
    active        INTEGER NOT NULL DEFAULT 0,
    activated_at  TEXT
);
INSERT INTO regions (key, active, activated_at) VALUES ('palanga', 1, datetime('now'));

-- Small key/value store for UI state kept on the server (selected region).
CREATE TABLE app_state (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
INSERT INTO app_state (key, value) VALUES ('selected_region', 'palanga');
