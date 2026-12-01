-- Private, per-member profile and appearance preferences.
-- There is intentionally no public profile lookup endpoint.
CREATE TABLE IF NOT EXISTS app_user_profiles (
    user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL DEFAULT '',
    username TEXT,
    bio TEXT NOT NULL DEFAULT '',
    avatar_style TEXT NOT NULL DEFAULT 'obsidian'
        CHECK (avatar_style IN ('obsidian','cyan','emerald','violet','amber','rose')),
    accent_color TEXT NOT NULL DEFAULT 'cyan'
        CHECK (accent_color IN ('cyan','mint','violet','amber','rose')),
    theme TEXT NOT NULL DEFAULT 'obsidian'
        CHECK (theme IN ('obsidian','midnight','emerald','violet')),
    timezone TEXT NOT NULL DEFAULT 'UTC',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (char_length(display_name) <= 40),
    CHECK (char_length(bio) <= 160),
    CHECK (username IS NULL OR username ~ '^[a-z0-9_]{3,20}$')
);
CREATE UNIQUE INDEX IF NOT EXISTS app_user_profiles_username_lower_uq
    ON app_user_profiles (lower(username)) WHERE username IS NOT NULL;
CREATE INDEX IF NOT EXISTS app_user_profiles_updated_idx
    ON app_user_profiles (updated_at DESC);
