-- Preserve all historical strategy performance.
-- This column remains for backwards compatibility only; no reset timestamp is written.
ALTER TABLE IF EXISTS jarvis_strategy_accounts
    ADD COLUMN IF NOT EXISTS performance_reset_at TIMESTAMPTZ;
