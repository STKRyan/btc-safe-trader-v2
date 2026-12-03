-- Member-owned paper trading accounts and isolated preferences/positions.
CREATE TABLE IF NOT EXISTS obsidian_member_paper_preferences (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    assets TEXT[] NOT NULL DEFAULT ARRAY['BTC','ETH','SOL']::TEXT[],
    strategies TEXT[] NOT NULL DEFAULT ARRAY['scalp','hold']::TEXT[],
    timeframes INTEGER[] NOT NULL DEFAULT ARRAY[5,15]::INTEGER[],
    auto_trade BOOLEAN NOT NULL DEFAULT false,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (cardinality(assets) BETWEEN 1 AND 7),
    CHECK (cardinality(strategies) BETWEEN 1 AND 4),
    CHECK (cardinality(timeframes) BETWEEN 1 AND 4)
);
CREATE TABLE IF NOT EXISTS obsidian_member_paper_positions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    asset TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
    strategy TEXT NOT NULL CHECK (strategy IN ('scalp','snipe','hold','mixed')),
    timeframe_minutes INTEGER NOT NULL CHECK (timeframe_minutes IN (5,15,60,240)),
    entry_price NUMERIC(24,10) NOT NULL CHECK (entry_price > 0),
    notional NUMERIC(16,2) NOT NULL CHECK (notional > 0),
    stop_price NUMERIC(24,10) NOT NULL,
    target_price NUMERIC(24,10) NOT NULL,
    opened_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','CLOSED')),
    exit_price NUMERIC(24,10),
    realized_pnl NUMERIC(16,8),
    net_return_pct NUMERIC(12,6),
    outcome TEXT CHECK (outcome IN ('WIN','LOSS','TIE','FLIP')),
    exit_reason TEXT,
    reasoning JSONB NOT NULL DEFAULT '{}'::jsonb,
    closed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS obsidian_member_paper_open_idx
    ON obsidian_member_paper_positions(user_id, opened_at DESC) WHERE status='OPEN';
CREATE INDEX IF NOT EXISTS obsidian_member_paper_history_idx
    ON obsidian_member_paper_positions(user_id, created_at DESC);
