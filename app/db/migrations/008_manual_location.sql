-- A position the owner corrected by hand (typed address or dragged pin). lat/lon/geo_precision
-- always hold the EFFECTIVE position (manual ones are stored as 'exact'), so in_polygon, dedupe
-- and the map need no special case. location_manual_at marks the row as hand-placed: scrapes
-- must not overwrite it. scraped_* keep what the scraper had found, so "Reset to scraped" can
-- restore it. manual_address is the address the owner typed, if any (display only).
ALTER TABLE listings ADD COLUMN location_manual_at TEXT;
ALTER TABLE listings ADD COLUMN manual_address TEXT;
ALTER TABLE listings ADD COLUMN scraped_lat REAL;
ALTER TABLE listings ADD COLUMN scraped_lon REAL;
ALTER TABLE listings ADD COLUMN scraped_geo_precision TEXT;
