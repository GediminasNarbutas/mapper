-- Post-release: mute price-drop alerts for a property. The flag is stored per listing, but the
-- effective rule is group-wide (the listing or any active member of its group has it set), so
-- members that join a group later inherit it and it survives group id churn.
ALTER TABLE listings ADD COLUMN price_alerts_ignored_at TEXT;
CREATE INDEX idx_listings_price_alerts_ignored ON listings (price_alerts_ignored_at)
    WHERE price_alerts_ignored_at IS NOT NULL;
