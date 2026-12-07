-- Fresh owner scoreboard for Scalp, Snipe and Flip only.
-- No trade, journal, market-data, or learning rows are deleted or rewritten.
ALTER TABLE IF EXISTS jarvis_strategy_accounts
    ADD COLUMN IF NOT EXISTS performance_reset_at TIMESTAMPTZ;

DO $$
BEGIN
    IF to_regclass('public.jarvis_strategy_accounts') IS NOT NULL THEN
        UPDATE jarvis_strategy_accounts a
           SET performance_reset_at = now()
          FROM app_users u
         WHERE a.user_id = u.id
           AND lower(trim(u.email)) = 'stkryanyt@gmail.com'
           AND a.strategy IN ('scalp','snipe','flip')
           AND a.performance_reset_at IS NULL;
    END IF;
END $$;
