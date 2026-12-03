-- Allow owner-issued Insane memberships without creating a Stripe charge.
ALTER TABLE app_membership_grants
    DROP CONSTRAINT IF EXISTS app_membership_grants_plan_check;

ALTER TABLE app_membership_grants
    ADD CONSTRAINT app_membership_grants_plan_check
    CHECK (plan IN ('standard', 'premium', 'insane'));
