-- M6 review: remember when a listing's detail page was last fetched, so listings whose detail
-- page cannot give exact coordinates are not refetched every day (the runner retries after 7 days).
ALTER TABLE listings ADD COLUMN detail_fetched_at TEXT;
