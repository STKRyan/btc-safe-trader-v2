CREATE TABLE IF NOT EXISTS jarvis_web_push_subscriptions (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    session_token_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Repair databases where an earlier version of migration 026 created the table
-- without the columns used by the current subscribe/send handlers.
ALTER TABLE jarvis_web_push_subscriptions
    ADD COLUMN IF NOT EXISTS session_token_hash TEXT;
ALTER TABLE jarvis_web_push_subscriptions
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE jarvis_web_push_subscriptions
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE INDEX IF NOT EXISTS idx_jarvis_web_push_subscriptions_user
    ON jarvis_web_push_subscriptions(user_id);
