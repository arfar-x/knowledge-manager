# Data Model: Storage

The database schema, the roles and grants, and what each table is for. Two
ideas shape it:

1. **The entry's shape is owned by pydantic, not by SQL.** `entry.data`
   holds the validated entry as JSONB; only the columns something filters,
   sorts or joins on are promoted out of it. One schema (the model) instead
   of two that drift, and a new entry field needs no migration.
2. **`entry_search` is derived and disposable.** It is the entry merged with
   its override, normalized for matching. Anything in it can be rebuilt from
   `entry` + `entry_override`, which is why a lost index is a resync rather
   than a restore (NFR-DEP-06).

Who may read or write what is not decided in the schema: the grants files do
that, and `kb init` applies them after the roles exist. Terms follow
`specs/glossary.md`.

## The catalog

### `entry`

One row per entry. Columns: `id` (primary key), `source_id`, `type`, `data`
(the whole validated entry as JSONB), `content_hash` (default empty),
`source_version`, `created_at`, `updated_at`, `last_seen_at`, `deleted_at`
(soft delete — a document can vanish because it was moved, because a
permission changed, or because the source had a bad day; all three come
back). Index `entry_source_live_idx` on `(source_id) WHERE deleted_at IS
NULL` — reconciliation's one hot query, "everything this source still owns".

Note: `created_at` exists both as a column and inside `data`; the two can
desync (a known drift, recorded in the spec's gaps).

### `entry_override`

`entry_id` (primary key), `data` (JSONB), `updated_at`. Deliberately NOT a
foreign key to `entry`: an override may be recorded before its entry exists,
and must outlive a purge-and-resync of the catalog — surviving every later
sync is the whole point (FR-OVR-06).

### `entry_search`

Derived and disposable. Columns: `entry_id` (primary key, foreign key to
`entry` with cascade), `type`, `tags` (text array), `indexable` (false for
a soft-deleted entry or one an override excludes — filtering is one boolean
rather than a join plus a rule duplicated in SQL), `title_norm`,
`keywords_norm`, `summary_norm`, `haystack` (everything concatenated: what
the trigram index filters on, before the per-field weighting scores what
survives). Normalized at write time; queries are normalized the same way
before they get here — both sides or neither (FR-TXT-03).

Indexes: a GIN trigram index on `haystack`, a GIN index on `tags`, a partial
index on `type WHERE indexable`. Matching needs only the `pg_trgm` extension
that ships with Postgres (NFR-DEP-01).

Rebuilt from `entry` + `entry_override` via one function (`_rebuild_search`)
— never patched, so there is one definition of what is searchable and it
lives in the domain. Never contains stored text (FR-CNT-09).

### `entry_content`

Kept document text, for sources that opt in. Columns: `entry_id` (primary
key, foreign key to `entry` with cascade — text never outlives the entry it
belongs to, FR-CNT-06), `source_version` (the version the text was read at;
a reader is only given text whose version matches the entry's, FR-CNT-11),
`body`, `truncated` (over the cap the start is kept and this says so,
FR-CNT-07), `original_bytes`, `stored_at`.

Its own table, not a field of `entry.data`: every search hit and every read
loads `entry.data`, and a 10 MB document there would make every search pay
for text it never shows. Here it is read only when somebody asks, one page
at a time, and Postgres keeps large values compressed out of line without
being asked.

### `source_visibility`

`source_id` (primary key), `groups` (text array, default empty), `roles`
(text array, default empty — added by migration 002), `updated_at`. Written
by the scheduler from the source configuration, read by the query path.
Empty groups and empty roles means everyone, including a caller that says
nothing about itself. A source with no row is visible to nobody (fail
closed, FR-VIS-04). Owned by capability 005.

## Syncing

### `source_checkpoint`

`source_id` (primary key), `cursor` (text, nullable), `updated_at`. Where
an incremental run resumes from. Opaque to everything but the source adapter
that wrote it: a timestamp for a wiki, a commit SHA map for a repository.
Owned by capabilities 002/004.

### `sync_run`

One row per run, written when it starts and finished when it ends, so a run
in progress is visible and a crash leaves a row that says so (FR-SCH-08).
Columns: `id` (big serial), `source_id`, `mechanism`, `status` (default
`'success'` — a known defect, capability 004 KD-004), `triggered_by`
(default `scheduled`), `mode`, `dry_run`, `forced`, `started_at`,
`finished_at`, counters `seen`/`created`/`updated`/`unchanged`/`revived`/
`missing`/`summarized` (how many model calls a run actually made — the claim
that an unchanged sync is free is only worth making if it is visible after
the fact), `rejected` (JSONB list), `content_stored`, `content_purged`,
`checkpoint`, `error`. Indexes on `(source_id, started_at DESC)` and
`(started_at DESC)`.

### `refresh_queue`

Lazy refresh: reading a stale entry asks for it to be re-checked. Columns:
`entry_id` (primary key), `requested_at`, `attempts` (counted so a document
that fails to refresh forever can be spotted rather than silently retried on
every drain), `last_error`. Index on `requested_at`.

A queue rather than a direct refresh, because of who is allowed to do what:
the query path holds a read-only role and no source credentials at all — it
could not re-read a page if it wanted to. The reader records "somebody cared
about this one"; the scheduler acts on it. Neither component grows a
privilege it should not have.

### `sync_request`

Work the admin console asks the scheduler to do. Columns: `id` (big serial),
`kind` (`sync` | `purge_content` | `retire_source` — the comment in the
schema predates the third), `source_id` (a source id, or `*`), `mode`,
`dry_run`, `forced`, `status` (`queued` | `running` | `done` | `failed` |
`cancelled`, default `queued`), `requested_at`, `requested_by`,
`started_at`, `finished_at`, `run_ids` (the runs this request produced),
`error`. Partial index on `requested_at WHERE status = 'queued'`.

### `scheduler_heartbeat`

One row (`id = 1` enforced by a check), rewritten on every scheduler tick:
`beat_at`, `approved`, `approved_from`, `summarizer` (`none` | `unknown` |
`ok` | `failing`), `summarizer_error`, `credentials` (JSONB — names and
booleans only, never values), `config_error`, `working_on`. How the console
knows the scheduler is alive and what it can see that the console cannot
(FR-SCH-12, FR-ADM-05).

## Operational state — the backup question

The section header in the schema says these tables are "not rebuildable from
the sources, so these tables are the ones that need backing up
(NFR-DEP-06)". The tables under it:

### `search_miss`

Searches that found nothing: `id`, `query`, `at`. Index on `query`. A ranked
list of what the organization has not written down. No retention or pruning
exists (capability 001's gap).

### `kb_source`

The console's copy of the source configuration: `id`, `kind`, `origin`
(`yaml` | `ui`), `enabled`, `config` (JSONB), `updated_at`. History, never a
second configuration — the file is what the scheduler reads and always wins
(FR-CFG-12).

### `kb_source_revision`

Append-only. `id`, `action` (create | update | delete | settings | file),
`source_id`, `actor`, `at`, `before_text`, `after_text`, `diff`,
`after_hash`. The whole file before and after, so any change can be undone
by hand (FR-CFG-12). Index on `at DESC`.

### `form_record`

Manual records, the `form` source's documents: `slug` (primary key), `title`
(JSONB), `body`, `type` (default `doc`), `tags`, `keywords`, `aliases`,
`owner_team`, `revision` (the document's version; moves on every save,
including one that only changes the summary), `summary` (JSONB — what the
operator approved), `created_at`, `updated_at`. Owned by capability 006.

**The backup lists disagree** (capability 007 KD-001): NFR-DEP-06 says "the
gap log and checkpoints"; this section header covers the four tables above
but not `entry_override`, `sync_run`, `refresh_queue` or `sync_request`; the
operator documentation adds manual records and source history. The
authoritative set is an open question (see the spec's clarifications).

## Migration bookkeeping

### `schema_migration`

`name` (primary key), `applied_at`. One row per applied migration. Migrations
are append-only once a deployment has one: a shipped file is never edited, a
change is a new numbered file (constitution XII). There is no checksum of an
applied file — tampering with a shipped migration after it was applied is
undetectable (recorded in the spec's gaps).

Shipped: `001_schema.sql` (everything above except `source_visibility.roles`)
and `002_source_visibility_roles.sql` (the `roles` column).

## Roles and grants

`kb init` creates the roles and applies the grants; nothing else does
(NFR-DEP-10). The point of the roles is that a process can only damage what
it is for:

| Role | Processes | May |
|---|---|---|
| owner | the scheduler, the CLI, the webhook receiver | Everything, including the schema's own objects. Holds the source credentials, so it is the only writer of the catalog. |
| `kb_reader` | the MCP server | `SELECT` on `entry`, `entry_override`, `entry_search`, `entry_content`, `source_checkpoint`, `source_visibility`, `refresh_queue`; `INSERT` on `search_miss` and `refresh_queue` (plus the gap log's sequence). Nothing else (NFR-DEP-05, FR-CNT-10). |
| `kb_admin` | the admin console, only when a password is configured | `SELECT` on every table; `INSERT, UPDATE, DELETE` on `form_record` and `kb_source`; `INSERT` only on `kb_source_revision` (history is append-only); `INSERT` on `sync_request` and `UPDATE (status, finished_at, error)` on it — a request is made by the console and answered by the scheduler, and the console may only cancel one. It cannot touch the catalog: entries, kept text, overrides, checkpoints (FR-ADM-04). |

The grants are idempotent and applied after the roles exist; a re-run leaves
them as they were (FR-INI-03). A test proves the console's role cannot write
the catalog.

## Connection model

One connection per process, not one per concern. Long-lived processes
(scheduler, console, MCP server) recover from a lost database connection
without being restarted (NFR-DEP-09): a connection known to be lost is
replaced before its next use, and one idle long enough to have been dropped
is checked first. A call cut off mid-way fails, not retried blindly. Each
write block commits when it completes — visible to other connections and
surviving the writing connection closing (NFR-DEP-07).