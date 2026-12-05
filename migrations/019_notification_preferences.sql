-- Per-account Jarvis notification controls. Defaults preserve existing alert behavior.
ALTER TABLE app_user_profiles
    ADD COLUMN IF NOT EXISTS notification_preferences JSONB NOT NULL
    DEFAULT '{"master_enabled":true,"market_5m":true,"market_15m":true,"buy_sell_confirmations":true,"reversals_failed_retests":true,"major_sweeps":true,"risk_warnings":true}'::jsonb;
