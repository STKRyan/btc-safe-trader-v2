-- Referral attribution and auditable subscription commissions.
CREATE TABLE IF NOT EXISTS app_referral_codes (
 user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
 code TEXT NOT NULL UNIQUE,
 active BOOLEAN NOT NULL DEFAULT TRUE,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app_referral_attributions (
 referred_user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
 referrer_user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
 referral_code TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 CHECK (referrer_user_id <> referred_user_id)
);
CREATE INDEX IF NOT EXISTS app_referral_attributions_referrer_idx ON app_referral_attributions(referrer_user_id);
CREATE TABLE IF NOT EXISTS app_referral_commissions (
 id BIGSERIAL PRIMARY KEY,
 invoice_id TEXT NOT NULL UNIQUE,
 referrer_user_id UUID NOT NULL REFERENCES app_users(id),
 referred_user_id UUID NOT NULL REFERENCES app_users(id),
 gross_amount_cents BIGINT NOT NULL CHECK (gross_amount_cents >= 0),
 commission_amount_cents BIGINT NOT NULL CHECK (commission_amount_cents >= 0),
 status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','paid','reversed')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 paid_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS app_referral_commissions_referrer_idx ON app_referral_commissions(referrer_user_id,status);
