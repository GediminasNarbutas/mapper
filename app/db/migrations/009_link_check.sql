-- Link check (C1): the daily run opens a sample of stored listings and marks the ones whose page
-- is gone (deleted, expired, sold). link_checked_at = when a listing's page was last opened by
-- the check (NULL = never; the rotation checks those first, then the oldest). gone_reason = why
-- the check removed it (shown in the removed list); NULL for a listing the check never removed.
ALTER TABLE listings ADD COLUMN link_checked_at TEXT;
ALTER TABLE listings ADD COLUMN gone_reason TEXT;
-- 1 when the CHECK itself set price_alerts_ignored_at (it was NULL), so that a listing which
-- reappears in a search can have that automatic ignore withdrawn. A user's own ignore is never
-- flagged and never touched.
ALTER TABLE listings ADD COLUMN link_gone_ignored INTEGER NOT NULL DEFAULT 0;
-- A listing still shown by the search needs TWO "gone" verdicts on different days before the
-- check removes it. This counts them; an alive verdict, or the listing reappearing after a
-- removal, resets it to 0.
ALTER TABLE listings ADD COLUMN link_gone_strikes INTEGER NOT NULL DEFAULT 0;
-- Per job: how many listings the link check found gone after that source's search jobs.
ALTER TABLE run_sources ADD COLUMN links_gone INTEGER NOT NULL DEFAULT 0;
