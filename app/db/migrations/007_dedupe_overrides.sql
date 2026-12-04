-- Manual duplicate decisions that survive every scrape run. A pair is stored once, smaller id
-- first. 'same' = the owner merged them by hand; 'different' = the owner split them, so the
-- automatic rules must never put them in one group (also not via a third listing).
CREATE TABLE dedupe_overrides (
    low_id INTEGER NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
    high_id INTEGER NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
    verdict TEXT NOT NULL CHECK (verdict IN ('same', 'different')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (low_id, high_id),
    CHECK (low_id < high_id)
);
CREATE INDEX idx_dedupe_overrides_high ON dedupe_overrides (high_id);
