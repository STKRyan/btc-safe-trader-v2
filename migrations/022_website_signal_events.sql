-- Durable latest-signal history for the web dashboard and paper worker.
-- Additive only: preserve all existing rows and tables.
CREATE TABLE IF NOT EXISTS website_signal_events (
    id BIGSERIAL PRIMARY KEY,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    asset TEXT NOT NULL,
    timeframe INTEGER NOT NULL,
    payload JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS website_signal_events_latest_idx
    ON website_signal_events (asset, timeframe, received_at DESC);
