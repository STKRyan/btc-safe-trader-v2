-- Temporary owner grants can be any tier and expire after 24 or 48 hours.
-- Existing grant rows, paid billing records, and permanent owner grants are preserved.
CREATE TABLE IF NOT EXISTS app_temporary_membership_grants (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    plan TEXT NOT NULL,
    granted_by UUID NOT NULL REFERENCES app_users(id),
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    note TEXT
);

ALTER TABLE app_temporary_membership_grants
    DROP CONSTRAINT IF EXISTS app_temporary_membership_grants_plan_check;
ALTER TABLE app_temporary_membership_grants
    DROP CONSTRAINT IF EXISTS app_temporary_membership_grants_plan_allowed_check;
ALTER TABLE app_temporary_membership_grants
    ADD CONSTRAINT app_temporary_membership_grants_plan_allowed_check
    CHECK (plan IN ('standard', 'premium', 'insane'));

CREATE INDEX IF NOT EXISTS app_temporary_membership_grants_expiry_idx
    ON app_temporary_membership_grants(expires_at);
