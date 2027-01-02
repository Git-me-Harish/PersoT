CREATE TABLE IF NOT EXISTS orbit_fact (
    id uuid PRIMARY KEY,
    revision integer NOT NULL DEFAULT 0,
    deleted boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS orbit_fact_proposal (
    id uuid PRIMARY KEY,
    fact_id uuid NOT NULL REFERENCES orbit_fact,
    base_revision integer NOT NULL CHECK (base_revision >= 0),
    content jsonb NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','confirmed','rejected')),
    created_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz,
    last_used_at timestamptz
);
CREATE INDEX IF NOT EXISTS orbit_fact_proposal_fact ON orbit_fact_proposal(fact_id,base_revision);
CREATE UNIQUE INDEX IF NOT EXISTS orbit_fact_confirmed_revision
    ON orbit_fact_proposal(fact_id,base_revision) WHERE state='confirmed';
