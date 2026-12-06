-- Allow the paper-only Jarvis worker to open independently tracked reversal positions.
ALTER TABLE obsidian_member_paper_positions
    DROP CONSTRAINT IF EXISTS obsidian_member_paper_positions_strategy_check;

ALTER TABLE obsidian_member_paper_positions
    ADD CONSTRAINT obsidian_member_paper_positions_strategy_check
    CHECK (strategy IN ('initial','scalp','snipe','hold','mixed','flip'));

CREATE INDEX IF NOT EXISTS obsidian_member_paper_flip_idx
    ON obsidian_member_paper_positions(user_id, asset, timeframe_minutes, closed_at DESC)
    WHERE strategy='flip';
