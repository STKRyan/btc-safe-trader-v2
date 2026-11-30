-- Per-member read-only exchange account connections. Secrets are encrypted by the app.
CREATE TABLE IF NOT EXISTS app_exchange_connections (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('polymarket','kalshi')),
    wallet_address TEXT,
    api_key_id_ciphertext BYTEA,
    private_key_ciphertext BYTEA,
    status TEXT NOT NULL DEFAULT 'connected' CHECK (status IN ('connected','error','revoked')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, provider),
    CHECK (
      (provider='polymarket' AND wallet_address IS NOT NULL AND api_key_id_ciphertext IS NULL AND private_key_ciphertext IS NULL)
      OR
      (provider='kalshi' AND wallet_address IS NULL AND api_key_id_ciphertext IS NOT NULL AND private_key_ciphertext IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS app_exchange_connections_user_idx
    ON app_exchange_connections (user_id, provider);
