-- Prices are integer EUR. Timestamps are ISO-8601 UTC text.

CREATE TABLE areas (
    id          INTEGER PRIMARY KEY,
    geojson     TEXT    NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL
);

CREATE TABLE listings (
    id             INTEGER PRIMARY KEY,
    source         TEXT    NOT NULL,
    source_id      TEXT    NOT NULL,
    url            TEXT    NOT NULL,
    title          TEXT,
    type           TEXT CHECK (type IN ('apartment', 'house', 'land')),
    price          INTEGER,
    area_m2        REAL,
    plot_ares      REAL,
    rooms          INTEGER,
    address        TEXT,
    lat            REAL,
    lon            REAL,
    geo_precision  TEXT CHECK (geo_precision IN ('exact', 'geocoded', 'approx')),
    thumbnail_path TEXT,
    first_seen     TEXT    NOT NULL,
    last_seen      TEXT    NOT NULL,
    removed_at     TEXT,
    group_id       INTEGER,
    UNIQUE (source, source_id)
);
CREATE INDEX idx_listings_lat_lon ON listings (lat, lon);
CREATE INDEX idx_listings_group_id ON listings (group_id);
CREATE INDEX idx_listings_removed_at ON listings (removed_at);

CREATE TABLE price_history (
    id          INTEGER PRIMARY KEY,
    listing_id  INTEGER NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
    price       INTEGER NOT NULL,
    seen_at     TEXT    NOT NULL
);
CREATE INDEX idx_price_history_listing ON price_history (listing_id);

CREATE TABLE runs (
    id           INTEGER PRIMARY KEY,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL DEFAULT 'running',
    trigger      TEXT NOT NULL DEFAULT 'scheduled'
);

CREATE TABLE run_sources (
    id           INTEGER PRIMARY KEY,
    run_id       INTEGER NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    source       TEXT    NOT NULL,
    status       TEXT    NOT NULL DEFAULT 'pending',
    found        INTEGER NOT NULL DEFAULT 0,
    new_count    INTEGER NOT NULL DEFAULT 0,
    updated      INTEGER NOT NULL DEFAULT 0,
    removed      INTEGER NOT NULL DEFAULT 0,
    blocked      INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    started_at   TEXT,
    finished_at  TEXT
);
CREATE INDEX idx_run_sources_run ON run_sources (run_id);

CREATE TABLE geocode_cache (
    query       TEXT PRIMARY KEY,
    lat         REAL,
    lon         REAL,
    created_at  TEXT NOT NULL
);
