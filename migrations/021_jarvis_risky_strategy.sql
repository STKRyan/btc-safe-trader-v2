-- Enable the independent Risky paper strategy while retaining all prior paper history.
ALTER TABLE obsidian_member_paper_positions
    DROP CONSTRAINT IF EXISTS obsidian_member_paper_positions_strategy_check;

ALTER TABLE obsidian_member_paper_positions
    ADD CONSTRAINT obsidian_member_paper_positions_strategy_check
    CHECK (strategy IN ('initial','risky','scalp','snipe','hold','mixed','flip'));

CREATE INDEX IF NOT EXISTS obsidian_member_paper_risky_idx
    ON obsidian_member_paper_positions(user_id, asset, closed_at DESC)
    WHERE strategy='risky';
