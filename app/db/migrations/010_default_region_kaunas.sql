-- A NEW install starts on Kaunas instead of Palanga. Migration 005 created the Palanga rows so
-- that databases from v1 (which held only Palanga) keep working; this swaps them, but only when
-- the database is brand new: no area saved and no listing stored. Anything older keeps its
-- regions and selection exactly as they are.
DELETE FROM regions
 WHERE key = 'palanga'
   AND NOT EXISTS (SELECT 1 FROM areas)
   AND NOT EXISTS (SELECT 1 FROM listings);
INSERT OR IGNORE INTO regions (key, active, activated_at)
SELECT 'kaunas', 1, datetime('now')
 WHERE NOT EXISTS (SELECT 1 FROM regions);
UPDATE app_state SET value = 'kaunas'
 WHERE key = 'selected_region'
   AND value = 'palanga'
   AND NOT EXISTS (SELECT 1 FROM areas)
   AND NOT EXISTS (SELECT 1 FROM listings)
   AND EXISTS (SELECT 1 FROM regions WHERE key = 'kaunas');
