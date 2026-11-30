-- Obsidian identity foundation. Additive migration; does not alter market-feed tables.
CREATE TABLE IF NOT EXISTS app_users (
    id UUID PRIMARY KEY,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_email'
        CHECK (status IN ('pending_email', 'active', 'locked', 'closed')),
    email_verified_at TIMESTAMPTZ,
    mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    mfa_secret_ciphertext BYTEA,
    mfa_secret_key_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ,
    CHECK (char_length(email) BETWEEN 3 AND 320),
    CHECK (char_length(password_hash) BETWEEN 20 AND 255),
    CHECK ((mfa_enabled = FALSE) OR (mfa_secret_ciphertext IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS app_users_email_lower_uq
    ON app_users (lower(email));

CREATE TABLE IF NOT EXISTS app_sessions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    token_hash BYTEA NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    user_agent_hash BYTEA,
    ip_prefix_hash BYTEA,
    CHECK (expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS app_sessions_user_active_idx
    ON app_sessions (user_id, expires_at) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS app_email_tokens (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK (purpose IN ('verify_email', 'reset_password')),
    token_hash BYTEA NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CHECK (expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS app_email_tokens_user_purpose_idx
    ON app_email_tokens (user_id, purpose, expires_at);

CREATE TABLE IF NOT EXISTS app_mfa_recovery_codes (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    code_hash BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    used_at TIMESTAMPTZ,
    UNIQUE (user_id, code_hash)
);

CREATE TABLE IF NOT EXISTS app_security_audit (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id UUID REFERENCES app_users(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    outcome TEXT NOT NULL CHECK (outcome IN ('success', 'failure', 'blocked', 'notice')),
    request_id TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    CHECK (char_length(event_type) BETWEEN 1 AND 80)
);
CREATE INDEX IF NOT EXISTS app_security_audit_user_time_idx
    ON app_security_audit (user_id, occurred_at DESC);
