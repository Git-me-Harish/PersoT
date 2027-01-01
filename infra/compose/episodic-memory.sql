CREATE TABLE IF NOT EXISTS orbit_episode_identity (
    task_id uuid NOT NULL,
    id uuid NOT NULL,
    PRIMARY KEY (task_id, id)
);

CREATE TABLE IF NOT EXISTS orbit_episode (
    task_id uuid NOT NULL,
    id uuid NOT NULL,
    namespace text NOT NULL,
    body text NOT NULL,
    source text NOT NULL,
    confidence double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    expires_at timestamptz NOT NULL,
    space text,
    embedding vector,
    terms tsvector GENERATED ALWAYS AS (to_tsvector('english', body)) STORED,
    PRIMARY KEY (task_id, id),
    FOREIGN KEY (task_id, id) REFERENCES orbit_episode_identity,
    CHECK ((space IS NULL) = (embedding IS NULL))
);
CREATE INDEX IF NOT EXISTS orbit_episode_scope ON orbit_episode(task_id, namespace, expires_at);
CREATE INDEX IF NOT EXISTS orbit_episode_terms ON orbit_episode USING gin(terms);
