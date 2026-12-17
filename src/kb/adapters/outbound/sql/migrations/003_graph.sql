-- kb: the graph layer (specs/009-knowledge-graph).
--
-- Three ideas shape it:
--
-- 1. **The graph is derived, full stop.** `graph_chunk`, `graph_edge` and
--    `graph_extraction` are rebuilt from entries, and nothing else writes
--    them. Changes that must survive a sync are made in the source documents:
--    the data sources are the source of truth, and the console only reads.
-- 2. **Endpoints are entries, never strings.** Extraction resolves every
--    triple's endpoints against the catalog before anything is stored
--    (FR-REL-07); an edge points at entry ids, so no edge can dangle and no
--    node is a name.
-- 3. **The hub is computed, never stored.** An entity is a resolution over
--    entries, assembled per question -- there is no table for it here.
--
-- Who may read or write what is not decided here: the grants files do that,
-- and `kb init` applies them after the roles exist.

-- ---------------------------------------------------------------------------
-- The derived layer -- written only by the sync funnel, rebuilt from entries
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS graph_chunk (
    entry_id TEXT NOT NULL REFERENCES entry (id) ON DELETE CASCADE,
    -- The 1-based position in the full document IS the adjacency: chunk
    -- (e, p) neighbours (e, p+1), so no edge rows duplicate it and none can
    -- drift from it (FR-CHK-04, FR-CHK-05).
    position INTEGER NOT NULL CHECK (position >= 1),
    text     TEXT NOT NULL,
    PRIMARY KEY (entry_id, position)
);

CREATE TABLE IF NOT EXISTS graph_edge (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind             TEXT NOT NULL,
    subject_entry_id TEXT NOT NULL REFERENCES entry (id) ON DELETE CASCADE,
    object_entry_id  TEXT NOT NULL REFERENCES entry (id) ON DELETE CASCADE,
    -- Provenance: the entry whose text produced the edge, and the chunk
    -- position within it when extraction ran from a chunk (FR-REL-03).
    prov_entry_id    TEXT NOT NULL REFERENCES entry (id) ON DELETE CASCADE,
    prov_position    INTEGER,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (subject_entry_id <> object_entry_id),
    -- A rebuild reproduces content, not row numbers, so content is compared
    -- by value; this key keeps one row per claim (FR-REL-08).
    CONSTRAINT graph_edge_one_row_per_claim
        UNIQUE NULLS NOT DISTINCT (kind, subject_entry_id, object_entry_id,
                                   prov_entry_id, prov_position)
);

-- The two traversal directions.
CREATE INDEX IF NOT EXISTS graph_edge_subject_idx ON graph_edge (subject_entry_id, kind);
CREATE INDEX IF NOT EXISTS graph_edge_object_idx ON graph_edge (object_entry_id, kind);

-- One document's validated model output, keyed by what produced it -- the
-- entry_content pattern (FR-REL-08). A changed document is a new content_hash
-- and a new row; the funnel prunes the entry's stale rows in the same step
-- (FR-REL-09). Rebuild reuses every row whose hash still matches, so
-- re-extraction happens only for changed documents. `vocab_version` is part
-- of the key so a vocabulary change cannot keep old-kind edges alive.
CREATE TABLE IF NOT EXISTS graph_extraction (
    entry_id       TEXT NOT NULL REFERENCES entry (id) ON DELETE CASCADE,
    content_hash   TEXT NOT NULL,
    vocab_version  TEXT NOT NULL,
    triples        JSONB NOT NULL,
    model          TEXT NOT NULL,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (entry_id, content_hash, vocab_version)
);
