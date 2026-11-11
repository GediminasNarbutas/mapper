-- M3: scraping lifecycle columns.

-- Removal detection: how many consecutive SUCCESSFUL runs of the listing's source did not see
-- it. Reset to 0 when seen. At 2 the listing gets removed_at (blocked/failed runs never count).
ALTER TABLE listings ADD COLUMN missed_runs INTEGER NOT NULL DEFAULT 0;

-- Stored (not computed per query) so list/map queries stay a plain WHERE. NULL = no coordinates.
-- It is a cache of "point inside the current default area": repo.recompute_in_polygon()
-- rebuilds it for all rows and runs whenever the area changes.
ALTER TABLE listings ADD COLUMN in_polygon INTEGER;
CREATE INDEX idx_listings_in_polygon ON listings (in_polygon);

-- run_sources: status is ok / blocked / failed; price_changed complements new/updated/removed.
ALTER TABLE run_sources ADD COLUMN price_changed INTEGER NOT NULL DEFAULT 0;
