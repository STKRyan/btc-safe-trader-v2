-- Separate promotional entitlements so a 24-hour Premium trial never overwrites
-- a member's existing owner grant or paid Stripe subscription.
CREATE TABLE IF NOT EXISTS app_membership_promotions (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    plan TEXT NOT NULL CHECK (plan = 'premium'),
    granted_by UUID NOT NULL REFERENCES app_users(id),
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    note TEXT NOT NULL DEFAULT 'promo_24h_premium_trial',
    CHECK (expires_at > granted_at)
);
CREATE INDEX IF NOT EXISTS app_membership_promotions_expiry_idx
    ON app_membership_promotions(expires_at);
