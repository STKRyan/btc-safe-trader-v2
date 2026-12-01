-- Allow short-lived, password-verified authenticator recovery tokens.
-- Existing verification and password-reset token purposes remain unchanged.
ALTER TABLE app_email_tokens
    DROP CONSTRAINT IF EXISTS app_email_tokens_purpose_check;

ALTER TABLE app_email_tokens
    ADD CONSTRAINT app_email_tokens_purpose_check
    CHECK (purpose IN ('verify_email', 'reset_password', 'reset_mfa'));
