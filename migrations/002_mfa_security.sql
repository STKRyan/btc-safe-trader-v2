-- Additive MFA tables. Never store raw one-time challenges or recovery codes.
CREATE TABLE IF NOT EXISTS app_mfa_challenges (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    challenge_hash BYTEA NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    attempts SMALLINT NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 10),
    consumed_at TIMESTAMPTZ,
    CHECK (expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS app_mfa_challenges_user_expiry_idx
    ON app_mfa_challenges (user_id, expires_at);

CREATE TABLE IF NOT EXISTS app_mfa_pending_enrollment (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    secret_ciphertext BYTEA NOT NULL,
    key_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);

-- Prevent replaying the same authenticator time-step across login challenges.
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS mfa_last_used_step BIGINT;
