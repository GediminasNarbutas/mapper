-- At most one default (current) area per region, enforced by the database.

-- Defensive repair first: if a race ever left several defaults in a region, keep the newest.
UPDATE areas SET is_default = 0
WHERE is_default = 1
  AND id < (SELECT MAX(a.id) FROM areas a WHERE a.region = areas.region AND a.is_default = 1);

CREATE UNIQUE INDEX IF NOT EXISTS ux_areas_region_default ON areas (region) WHERE is_default = 1;
