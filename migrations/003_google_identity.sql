-- Google identity links are separate from password credentials.
CREATE TABLE IF NOT EXISTS app_auth_identities (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('google')),
    provider_subject TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_subject),
    UNIQUE (user_id, provider)
);
CREATE INDEX IF NOT EXISTS app_auth_identities_user_idx
    ON app_auth_identities (user_id);
