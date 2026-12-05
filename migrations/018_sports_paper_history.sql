-- Account-synced sports practice slips. This table stores simulations only.
CREATE TABLE IF NOT EXISTS obsidian_member_sports_paper_history (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    history JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (jsonb_typeof(history) = 'array')
);
