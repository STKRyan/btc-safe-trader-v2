-- Fresh scoreboard baseline for the live Scalp, Snipe and Flip columns.
-- Historical rows in the 5m and 15m strategy trade tables remain untouched.
CREATE TABLE IF NOT EXISTS jarvis_strategy_engine_scoreboard_resets (
    strategy TEXT PRIMARY KEY,
    reset_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO jarvis_strategy_engine_scoreboard_resets(strategy)
VALUES ('SCALP'), ('SNIPE'), ('FLIP')
ON CONFLICT (strategy) DO NOTHING;
