-- kb: the code layer (specs/010-cross-repo-facts).
--
-- Four ideas shape it:
--
-- 1. **Everything is derived, keyed by commit.** `code_map` is the extractor's
--    structural output for one repository at one commit; `code_node`/
--    `code_edge` are built from it. A re-sync at an unchanged commit touches
--    nothing; a new commit replaces the project's rows in one transaction, so
--    a reader sees the old layer or the new one, never a partial one
--    (FR-CGR-01, FR-CGR-05).
-- 2. **Structure, never text.** A node carries a kind, a label and evidence --
--    file, line, and the commit the version was extracted from -- so a caller
--    can fetch the real resource. No column holds a code line (FR-CGR-03).
-- 3. **The catalog stays pointers.** One `system` entry per indexed repository
--    lives in `entry`, through the write funnel; this layer references it by
--    source and project, never duplicates it (FR-SYS-01).
-- 4. **A decision is a lens, not a row of truth.** `review_decision` survives
--    regeneration and is applied on read, but stores the evidence version it
--    judged; when the evidence moves it stops applying and is cleared
--    (FR-FCT-04, FR-COR-04).
--
-- Who may read or write what is not decided here: the grants files do that,
-- and `kb init` applies them after the roles exist.

-- ---------------------------------------------------------------------------
-- The extractor's output per repository and commit -- the rebuild source
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS code_map (
    source_id    TEXT NOT NULL,
    project_path TEXT NOT NULL,
    commit       TEXT NOT NULL,
    -- The validated CodeMapDraft (nodes, edges, url references). Structure
    -- and evidence pointers only -- never code text (FR-CGR-02/03).
    draft        JSONB NOT NULL,
    extracted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id, project_path)
);

-- ---------------------------------------------------------------------------
-- The derived code graph -- written only by the indexing run, rebuilt from
-- the code maps in one transaction (FR-CGR-05)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS code_node (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id    TEXT NOT NULL,
    project_path TEXT NOT NULL,
    -- The commit this row's map was extracted from: the version the
    -- evidence points into (FR-CGR-03). Identity is per node key, so a
    -- re-extraction replaces the project's rows wholesale.
    commit       TEXT NOT NULL,
    node_key     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    label        TEXT NOT NULL,
    -- {"file": ..., "line": ..., "blob": ...} -- enough to fetch the real
    -- resource at the version it was read from, never the code itself
    -- (FR-CGR-03).
    evidence     JSONB NOT NULL,
    CONSTRAINT code_node_one_row_per_key
        UNIQUE (source_id, project_path, node_key)
);

-- Endpoint lookups (path-based questions) and kind facets.
CREATE INDEX IF NOT EXISTS code_node_key_idx ON code_node (node_key);
CREATE INDEX IF NOT EXISTS code_node_kind_idx ON code_node (source_id, project_path, kind);

CREATE TABLE IF NOT EXISTS code_edge (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id        TEXT NOT NULL,
    project_path     TEXT NOT NULL,
    commit           TEXT NOT NULL,
    relation         TEXT NOT NULL,
    from_key         TEXT NOT NULL,
    -- A cross-repo edge names both ends' repositories explicitly: the row is
    -- owned by the calling repository, and the far end may live anywhere.
    to_source_id     TEXT NOT NULL,
    to_project_path  TEXT NOT NULL,
    to_key           TEXT NOT NULL,
    confidence       TEXT NOT NULL,
    evidence         JSONB NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT code_edge_one_row_per_claim
        UNIQUE (source_id, project_path, from_key,
                to_source_id, to_project_path, to_key, relation)
);

-- The walk direction: every edge pointing INTO a node (its consumers).
CREATE INDEX IF NOT EXISTS code_edge_to_idx
    ON code_edge (to_source_id, to_project_path, to_key);
CREATE INDEX IF NOT EXISTS code_edge_from_idx
    ON code_edge (source_id, project_path, from_key);

-- ---------------------------------------------------------------------------
-- Facts: inferred claims with evidence, a contract grade and a confidence --
-- derived, never catalog entries (FR-FCT-01). The human lens beside them.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS fact (
    -- Stable across evidence moves and regenerations: the identity a decision
    -- attaches to (FR-FCT-03).
    fact_key    TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    subject     TEXT NOT NULL,
    object      TEXT NOT NULL,
    -- explicit (derived from a contract artifact) or inferred (from code
    -- analysis) -- the grade decides whether review is required (FR-FCT-02).
    grade       TEXT NOT NULL,
    confidence  DOUBLE PRECISION NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    -- Every repository the fact names; it is visible exactly when all of
    -- them are (the fail-closed rule, extended).
    repos       TEXT[] NOT NULL,
    evidence    JSONB NOT NULL,
    conditions  TEXT[] NOT NULL DEFAULT '{}',
    -- The evidence version this fact was derived from; a decision stores the
    -- version it judged, and stops applying when this moves (FR-COR-04).
    evidence_at TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS review_decision (
    -- The correction-feedback pipeline generalizes the override pattern
    -- beyond entries (FR-COR-01): item_kind names the generated thing,
    -- item_key its identity. Today `fact`; tomorrow whatever else is
    -- inferred.
    item_kind   TEXT NOT NULL,
    item_key    TEXT NOT NULL,
    action      TEXT NOT NULL,
    correction  TEXT,
    evidence_at TEXT NOT NULL,
    decided_by  TEXT NOT NULL,
    decided_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (item_kind, item_key)
);

-- ---------------------------------------------------------------------------
-- Review decisions ride the request queue (FR-COR-02): the console may write
-- `sync_request` and nothing generated, so an accept/reject/correct is a row
-- here whose payload names the fact, the action and (for a correct) the
-- one-shot instructions. The scheduler blanks the instructions once they have
-- run (FR-COR-03), so `payload` never persists correction text.
-- ---------------------------------------------------------------------------

ALTER TABLE sync_request ADD COLUMN IF NOT EXISTS payload JSONB;