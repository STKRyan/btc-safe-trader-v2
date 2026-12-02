-- Owner-controlled Standard and Premium entitlements. Grants do not create Stripe charges.
CREATE TABLE IF NOT EXISTS app_membership_grants (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    plan TEXT NOT NULL CHECK (plan IN ('standard','premium')),
    granted_by UUID NOT NULL REFERENCES app_users(id),
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ,
    note TEXT NOT NULL DEFAULT '',
    CHECK (expires_at IS NULL OR expires_at > granted_at)
);
CREATE INDEX IF NOT EXISTS app_membership_grants_expiry_idx
    ON app_membership_grants(expires_at) WHERE expires_at IS NOT NULL;
