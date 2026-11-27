-- kb: the schema.
--
-- Two ideas shape it:
--
-- 1. **The entry's shape is owned by pydantic, not by SQL.** `entry.data` holds
--    the validated entry as JSONB; only the columns something filters, sorts or
--    joins on are promoted out of it. That keeps one schema (the model) instead
--    of two that drift, and a new entry field needs no migration.
-- 2. **`entry_search` is derived and disposable.** It is the entry merged with
--    its override, normalized for matching. Anything in it can be rebuilt from
--    `entry` + `entry_override`, which is why a lost index is a resync rather
--    than a restore (NFR-DEP-06).
--
-- Who may read or write what is not decided here: `grants.sql` does that, and
-- `kb init` applies it after the roles exist.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS schema_migration (
    name       TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- The catalog
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS entry (
    id             TEXT PRIMARY KEY,
    source_id      TEXT NOT NULL,
    type           TEXT NOT NULL,
    data           JSONB NOT NULL,
    content_hash   TEXT NOT NULL DEFAULT '',
    source_version TEXT,
    created_at     TIMESTAMPTZ,
    updated_at     TIMESTAMPTZ,
    last_seen_at   TIMESTAMPTZ,
    -- Soft delete: a document can vanish because it was moved, because a
    -- permission changed, or because the source had a bad day. All three come
    -- back (FR-REC-05).
    deleted_at     TIMESTAMPTZ
);

-- Reconciliation's one hot query: "everything this source still owns".
CREATE INDEX IF NOT EXISTS entry_source_live_idx ON entry (source_id) WHERE deleted_at IS NULL;

-- Human corrections. Deliberately NOT a foreign key to `entry`: an override may
-- be recorded before its entry exists, and must outlive a purge-and-resync of
-- the catalog -- surviving every later sync is the whole point (FR-OVR-06).
CREATE TABLE IF NOT EXISTS entry_override (
    entry_id   TEXT PRIMARY KEY,
    data       JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS entry_search (
    entry_id      TEXT PRIMARY KEY REFERENCES entry (id) ON DELETE CASCADE,
    type          TEXT NOT NULL,
    tags          TEXT[] NOT NULL DEFAULT '{}',
    -- False for a soft-deleted entry or one an override excludes, so filtering
    -- is one boolean rather than a join plus a rule duplicated in SQL.
    indexable     BOOLEAN NOT NULL DEFAULT TRUE,
    -- Normalized (kb.domain.text) at write time, and queries are normalized the
    -- same way before they get here -- both sides or neither.
    title_norm    TEXT NOT NULL DEFAULT '',
    keywords_norm TEXT NOT NULL DEFAULT '',
    summary_norm  TEXT NOT NULL DEFAULT '',
    -- Everything concatenated: what the trigram index filters on, before the
    -- per-field weighting scores what survives.
    haystack      TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS entry_search_haystack_trgm ON entry_search USING gin (haystack gin_trgm_ops);
CREATE INDEX IF NOT EXISTS entry_search_tags_idx ON entry_search USING gin (tags);
CREATE INDEX IF NOT EXISTS entry_search_type_idx ON entry_search (type) WHERE indexable;

-- Raw content: the text of documents whose source opts in (spec §6.10).
--
-- Its own table, not a field of `entry.data`: every search hit and every `get`
-- loads `entry.data`, and a 10 MB document there would make every search pay
-- for text it never shows. Here it is only read when somebody asks for it, one
-- page at a time, and Postgres keeps large values compressed out of line
-- (TOAST) without being asked. Derived, like the rest of the catalog.
CREATE TABLE IF NOT EXISTS entry_content (
    -- Text never outlives the entry it belongs to (FR-CNT-06).
    entry_id       TEXT PRIMARY KEY REFERENCES entry (id) ON DELETE CASCADE,
    -- The version the text was read at. A reader is only given text whose
    -- version matches the entry's, so a summary and a body from two different
    -- versions of a document are never served together (FR-CNT-11).
    source_version TEXT,
    body           TEXT NOT NULL,
    -- Over `raw_content_max_bytes` the start is kept and this says so; the
    -- whole document's size goes beside it (FR-CNT-07).
    truncated      BOOLEAN NOT NULL DEFAULT FALSE,
    original_bytes BIGINT NOT NULL,
    stored_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Which groups may see a source (spec §6.12). Written by the scheduler from the
-- source configuration, read by the query path. Empty `groups` means everyone,
-- including a caller that says nothing about itself. A source with no row is
-- visible to nobody (fail closed).
CREATE TABLE IF NOT EXISTS source_visibility (
    source_id  TEXT PRIMARY KEY,
    groups     TEXT[] NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Syncing
-- ---------------------------------------------------------------------------

-- Where an incremental run resumes from. Opaque to everything but the source
-- adapter that wrote it: a timestamp for a wiki, a commit SHA for a repository.
CREATE TABLE IF NOT EXISTS source_checkpoint (
    source_id  TEXT PRIMARY KEY,
    cursor     TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A run is written when it starts and finished when it ends, so a run in
-- progress is visible and a crash leaves a row that says so (FR-SCH-08).
CREATE TABLE IF NOT EXISTS sync_run (
    id             BIGSERIAL PRIMARY KEY,
    source_id      TEXT        NOT NULL,
    mechanism      TEXT        NOT NULL,
    status         TEXT        NOT NULL DEFAULT 'success',
    triggered_by   TEXT        NOT NULL DEFAULT 'scheduled',
    mode           TEXT,
    dry_run        BOOLEAN     NOT NULL DEFAULT FALSE,
    forced         BOOLEAN     NOT NULL DEFAULT FALSE,
    started_at     TIMESTAMPTZ NOT NULL,
    finished_at    TIMESTAMPTZ,
    seen           INTEGER     NOT NULL DEFAULT 0,
    created        INTEGER     NOT NULL DEFAULT 0,
    updated        INTEGER     NOT NULL DEFAULT 0,
    unchanged      INTEGER     NOT NULL DEFAULT 0,
    revived        INTEGER     NOT NULL DEFAULT 0,
    missing        INTEGER     NOT NULL DEFAULT 0,
    -- How many model calls a run actually made. The claim that an unchanged
    -- sync is free is only worth making if it is visible after the fact.
    summarized     INTEGER     NOT NULL DEFAULT 0,
    rejected       JSONB       NOT NULL DEFAULT '[]',
    content_stored INTEGER     NOT NULL DEFAULT 0,
    content_purged INTEGER     NOT NULL DEFAULT 0,
    checkpoint     TEXT,
    error          TEXT
);
CREATE INDEX IF NOT EXISTS sync_run_source_idx ON sync_run (source_id, started_at DESC);
CREATE INDEX IF NOT EXISTS sync_run_started_idx ON sync_run (started_at DESC);

-- Lazy refresh: reading a stale entry asks for it to be re-checked.
--
-- A queue rather than a direct refresh, because of who is allowed to do what.
-- The MCP server holds a read-only database role and no source credentials at
-- all -- it could not re-read a wiki page if it wanted to. The scheduler has
-- both. So the reader records "somebody cared about this one", and the
-- scheduler acts on it: the entries people actually read stay freshest, and
-- neither component grows a privilege it should not have.
CREATE TABLE IF NOT EXISTS refresh_queue (
    entry_id     TEXT PRIMARY KEY,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Counted so a document that fails to refresh forever can be spotted
    -- rather than silently retried on every drain.
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT
);
CREATE INDEX IF NOT EXISTS refresh_queue_order_idx ON refresh_queue (requested_at);

-- Work the admin console asks the scheduler to do. The console holds no source
-- credentials and never writes the catalog, so it cannot do these itself; the
-- scheduler drains this queue one request at a time (FR-SCH-11).
CREATE TABLE IF NOT EXISTS sync_request (
    id           BIGSERIAL PRIMARY KEY,
    -- 'sync' | 'purge_content'
    kind         TEXT        NOT NULL,
    -- A source id, or '*' for every enabled source.
    source_id    TEXT        NOT NULL,
    mode         TEXT,
    dry_run      BOOLEAN     NOT NULL DEFAULT FALSE,
    forced       BOOLEAN     NOT NULL DEFAULT FALSE,
    -- queued | running | done | failed | cancelled
    status       TEXT        NOT NULL DEFAULT 'queued',
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    requested_by TEXT        NOT NULL DEFAULT 'admin',
    started_at   TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ,
    -- The runs this request produced ('*' makes one per source).
    run_ids      BIGINT[]    NOT NULL DEFAULT '{}',
    error        TEXT
);
CREATE INDEX IF NOT EXISTS sync_request_queue_idx ON sync_request (requested_at) WHERE status = 'queued';

-- One row, rewritten on every scheduler tick: how the console knows the
-- scheduler is alive, and what it can see that the console cannot (whether the
-- credential variables a source names are set). Names and booleans only.
CREATE TABLE IF NOT EXISTS scheduler_heartbeat (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    beat_at           TIMESTAMPTZ NOT NULL,
    approved          BOOLEAN     NOT NULL DEFAULT TRUE,
    approved_from     TEXT        NOT NULL DEFAULT 'default',
    summarizer        TEXT        NOT NULL DEFAULT 'none',   -- none | unknown | ok | failing
    summarizer_error  TEXT,
    credentials       JSONB       NOT NULL DEFAULT '{}',
    config_error      TEXT,
    working_on        TEXT
);

-- ---------------------------------------------------------------------------
-- Operational state: not rebuildable from the sources, so these tables are the
-- ones that need backing up (NFR-DEP-06).
-- ---------------------------------------------------------------------------

-- Searches that found nothing: a ranked list of what the organization has not
-- written down.
CREATE TABLE IF NOT EXISTS search_miss (
    id    BIGSERIAL PRIMARY KEY,
    query TEXT NOT NULL,
    at    TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS search_miss_query_idx ON search_miss (query);

-- The console's copy of the source configuration. The file is what the
-- scheduler reads and always wins (FR-CFG-12); this is for the console to
-- query, and for history.
CREATE TABLE IF NOT EXISTS kb_source (
    id         TEXT PRIMARY KEY,
    kind       TEXT        NOT NULL,
    -- 'yaml' for what the file declared, 'ui' for what the console added.
    origin     TEXT        NOT NULL DEFAULT 'yaml',
    enabled    BOOLEAN     NOT NULL DEFAULT FALSE,
    config     JSONB       NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Append-only. The whole file before and after, so any change can be undone by
-- hand.
CREATE TABLE IF NOT EXISTS kb_source_revision (
    id          BIGSERIAL PRIMARY KEY,
    -- create | update | delete | settings | file (changed outside the console)
    action      TEXT        NOT NULL,
    source_id   TEXT,
    actor       TEXT        NOT NULL,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    before_text TEXT        NOT NULL,
    after_text  TEXT        NOT NULL,
    diff        TEXT        NOT NULL DEFAULT '',
    after_hash  TEXT        NOT NULL
);
CREATE INDEX IF NOT EXISTS kb_source_revision_at_idx ON kb_source_revision (at DESC);

-- Manual records, the `form` source's documents (FR-SRC-07). `revision` is the
-- document's version: it moves on every save, including one that only changes
-- the summary, which is what makes the content-hash gate publish it.
CREATE TABLE IF NOT EXISTS form_record (
    slug        TEXT PRIMARY KEY,
    title       JSONB       NOT NULL,
    body        TEXT        NOT NULL,
    type        TEXT        NOT NULL DEFAULT 'doc',
    tags        TEXT[]      NOT NULL DEFAULT '{}',
    keywords    TEXT[]      NOT NULL DEFAULT '{}',
    aliases     TEXT[]      NOT NULL DEFAULT '{}',
    owner_team  TEXT,
    revision    INTEGER     NOT NULL DEFAULT 1,
    -- What the operator approved the entry should say, per language. A record
    -- is never summarized behind the operator's back: the model is asked only
    -- when they press the button, and what they keep is stored here (FR-ADM-13).
    summary     JSONB       NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
