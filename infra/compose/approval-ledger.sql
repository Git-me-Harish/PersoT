BEGIN;

CREATE TABLE IF NOT EXISTS orbit_operator_identity (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    user_handle uuid NOT NULL DEFAULT gen_random_uuid()
);
INSERT INTO orbit_operator_identity DEFAULT VALUES ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS orbit_operator_passkey (
    credential_id bytea PRIMARY KEY,
    public_key bytea NOT NULL,
    sign_count bigint NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_at timestamptz
);

CREATE TABLE IF NOT EXISTS orbit_approval (
    decision_id uuid PRIMARY KEY,
    task_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    action_digest text NOT NULL CHECK (action_digest ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL,
    state text NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'approved', 'rejected', 'claimed')),
    decided_at timestamptz,
    claimed_at timestamptz,
    CHECK ((state = 'pending') = (decided_at IS NULL)),
    CHECK ((state = 'claimed') = (claimed_at IS NOT NULL))
);

-- Multiple reviews can exist after edits. At most one can authorize this operation.
ALTER TABLE orbit_approval ADD COLUMN IF NOT EXISTS review_document text;
ALTER TABLE orbit_approval ADD COLUMN IF NOT EXISTS traceparent text;
ALTER TABLE orbit_approval ADD COLUMN IF NOT EXISTS settlement_traceparent text;
ALTER TABLE orbit_approval ADD COLUMN IF NOT EXISTS operator_credential bytea REFERENCES orbit_operator_passkey(credential_id);
ALTER TABLE orbit_approval ADD COLUMN IF NOT EXISTS operator_proof text;
CREATE TABLE IF NOT EXISTS orbit_standing_rule (
    rule_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_decision uuid NOT NULL REFERENCES orbit_approval(decision_id),
    scope_digest text NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);
CREATE INDEX IF NOT EXISTS orbit_active_rule_scope ON orbit_standing_rule(scope_digest)
    WHERE revoked_at IS NULL;
ALTER TABLE orbit_approval ADD COLUMN IF NOT EXISTS rule_id uuid REFERENCES orbit_standing_rule(rule_id);
CREATE UNIQUE INDEX IF NOT EXISTS orbit_review_per_action
    ON orbit_approval (task_id, operation_id, action_digest) WHERE review_document IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS orbit_one_claim_per_operation
    ON orbit_approval (task_id, operation_id) WHERE state = 'claimed';

CREATE TABLE IF NOT EXISTS orbit_write_intent (
    task_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    decision_id uuid NOT NULL UNIQUE REFERENCES orbit_approval (decision_id),
    action_digest text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (task_id, operation_id)
);

CREATE TABLE IF NOT EXISTS orbit_write_result (
    decision_id uuid PRIMARY KEY REFERENCES orbit_write_intent (decision_id),
    receipt text NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

ALTER TABLE orbit_write_intent ADD COLUMN IF NOT EXISTS recovery_started_at timestamptz;
-- Local writes share the task/operation key with approved external writes.
ALTER TABLE orbit_write_intent ALTER COLUMN decision_id DROP NOT NULL;
ALTER TABLE orbit_write_intent ADD COLUMN IF NOT EXISTS local_receipt text;
ALTER TABLE orbit_write_intent ADD COLUMN IF NOT EXISTS local_completed_at timestamptz;

CREATE OR REPLACE FUNCTION orbit_settle_approval(
    decision uuid, digest text, approved boolean
) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
    IF approved IS NULL THEN RETURN false; END IF;
    UPDATE orbit_approval
       SET state = CASE WHEN approved THEN 'approved' ELSE 'rejected' END,
           decided_at = clock_timestamp()
     WHERE decision_id = decision AND action_digest = digest
       AND state = 'pending' AND expires_at > clock_timestamp();
    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION orbit_claim_approval(
    decision uuid, task uuid, operation uuid, digest text
) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
    UPDATE orbit_approval SET state = 'claimed', claimed_at = clock_timestamp()
     WHERE decision_id = decision AND task_id = task AND operation_id = operation
       AND action_digest = digest AND state = 'approved' AND expires_at > clock_timestamp();
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO orbit_write_intent (task_id, operation_id, decision_id, action_digest)
        VALUES (task, operation, decision, digest);
    RETURN true;
EXCEPTION WHEN unique_violation THEN
    RETURN false;
END;
$$;

COMMIT;
