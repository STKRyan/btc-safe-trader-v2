-- Google OpenID Connect identity binding for Obsidian accounts.
ALTER TABLE app_users
    ADD COLUMN IF NOT EXISTS google_sub TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS app_users_google_sub_unique
    ON app_users (google_sub)
    WHERE google_sub IS NOT NULL;
