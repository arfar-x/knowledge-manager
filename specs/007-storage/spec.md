# Feature Specification: Storage

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

The database and what creates it: one Postgres instance with the `pg_trgm`
extension, a schema whose entry shape is owned by the domain model rather
than by SQL, three least-privilege roles, and `kb init` — the one idempotent
operation that creates roles, applies migrations, applies grants and
scaffolds the source configuration. The full schema is
[data-model.md](data-model.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Prepare a deployment with one command (Priority: P1)

The operator runs `kb init` against a fresh database. It creates the query
path's role (`kb_reader`) with the configured password and the console's
(`kb_admin`) only when a password for it is configured; on a re-run it reset
the password rather than failing. It applies every migration not yet
recorded, once each, and reports which it applied. It grants each role
exactly what it is for, after the schema exists; a re-run leaves the grants
as they were. When the source configuration file is missing it writes it from
the shipped template; it never touches a file that exists. A missing required
setting is reported by name and nothing is created.

**Why this priority**: NFR-DEP-10 — nothing but `kb init` creates the schema,
the roles or the grants, and every service waits for it.

**Independent Test**: Run `init` twice against a fresh database; verify the
first run creates roles, applies both migrations and the grants, and the
second reports no migrations and leaves the grants as they were. Run it with
a required setting missing; verify it names the setting and creates nothing.

**Acceptance Scenarios**:

1. **Given** a fresh database, **when** `init` runs, **then** it creates
   `kb_reader` with the configured password and `kb_admin` only when a
   password is configured, and a re-run resets the password rather than
   failing (FR-INI-01).
2. **Given** pending migrations, **when** `init` runs, **then** each is
   applied once and the report names what was applied (FR-INI-02).
3. **Given** the schema, **when** `init` runs, **then** each role is granted
   exactly what it is for (NFR-DEP-05, FR-ADM-04), and a re-run leaves the
   grants as they were (FR-INI-03).
4. **Given** a missing configuration file, **when** `init` runs, **then** it
   writes the template; an empty directory standing where the file should be
   is replaced; an existing file is never touched (FR-INI-04).
5. **Given** a missing required setting, **when** `init` runs, **then** it
   reports the setting by name and creates nothing (FR-INI-05).

---

### User Story 2 - Each process connects as the role it is for (Priority: P1)

The MCP server connects as `kb_reader`: it reads the catalog and appends to
the gap log and the refresh queue, nothing else. The scheduler, CLI and
webhook receiver connect as the owner — the only writers of the catalog. The
console connects as `kb_admin`: reads everything, writes only its own tables.
A test proves the console's role cannot write the catalog, and one proves the
query path's role cannot write it either.

**Why this priority**: NFR-DEP-05 and FR-ADM-04 — a process can only damage
what it is for.

**Independent Test**: As `kb_reader`, attempt an insert into `entry` and an
update of `entry_override`; verify both are refused. As `kb_admin`, attempt
an insert into `entry`; verify it is refused.

**Acceptance Scenarios**:

1. **Given** the query path's role, **when** it reads and appends, **then**
   it can select the catalog and insert into the gap log and the refresh
   queue, and nothing else (NFR-DEP-05).
2. **Given** the console's role, **when** it attempts any catalog write,
   **then** it is refused (FR-ADM-04, capability 006).

---

### User Story 3 - A lost connection recovers without a restart (Priority: P1)

A long-lived process — scheduler, console, MCP server — loses its database
connection (a restart of the database, a dropped idle connection). Before
its next use the lost connection is replaced; one idle long enough to have
been dropped is checked first. A call cut off mid-way fails, not retried
blindly. A completed write is committed: visible to other connections, and
surviving the writing connection closing.

**Why this priority**: NFR-DEP-09 and NFR-DEP-07 — the alternative is a
service that dies quietly after the first network blip.

**Independent Test**: Kill the database connection under a running service;
verify the next operation replaces the connection and succeeds; verify a
mid-call cut fails once rather than being retried.

**Acceptance Scenarios**:

1. **Given** a lost connection, **when** the process next uses it, **then**
   it is replaced before use, without a restart (NFR-DEP-09).
2. **Given** an idle connection, **when** it is about to be used, **then** it
   is checked first (NFR-DEP-09).
3. **Given** a completed write, **when** the writing connection closes,
   **then** the write is visible to other connections and survives
   (NFR-DEP-07).

---

### User Story 4 - Lose the database, lose only what cannot be rebuilt (Priority: P2)

The index is derived: `entry_search` is rebuilt from entries and overrides,
a lost index is a resync rather than a restore. The operational state — the
gap log, checkpoints, and the console's history — is not rebuildable from
the sources. The catalog itself is rebuildable from the sources plus a sync.

**Why this priority**: NFR-DEP-06 sets what must be backed up; getting the
set wrong is how an "accident" becomes a lost gap log or lost manual
records.

**Independent Test**: Delete `entry_search` rows; re-sync; verify search
works again with identical results. Verify which tables the documentation
lists as needing backup — and note where the lists disagree (KD-001).

**Acceptance Scenarios**:

1. **Given** a lost or corrupted derived index, **when** a re-sync runs,
   **then** search is restored without a restore (NFR-DEP-06).
2. **Given** a database loss, **when** the operator consults the backup
   guidance, **then** the authoritative set of tables is unambiguous
   (KD-001 — currently three documents give three different lists).

### Edge Cases

- Migrations are append-only once a deployment has one: a shipped file is
  never edited, a change is a new numbered file (constitution XII). There is
  no checksum — tampering with an applied migration file is undetectable
  (GAP-002).
- `kb init` runs as the database owner, because only the owner may create
  roles and grant on its tables; nothing else in the service does that.
- The repository ships the directory the configuration is written into
  (FR-INI-06), so a container running as the operator's own user can create
  the file there instead of finding a root-owned directory Docker made.
- A bind mount that Docker created as an empty directory (the usual accident
  when a file mount's source does not exist) is replaced by the template;
  anything else is left exactly as the operator made it.
- The search extension is `pg_trgm`, which ships with plain Postgres — no
  dedicated retrieval service, no extension to install (NFR-DEP-01).

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### Initialization — `FR-INI`

| id | Requirement | Status |
|---|---|---|
| FR-INI-01 | `kb init` MUST create the query path's database role (`kb_reader`) with the configured password, and the console's (`kb_admin`) only when a password for it is configured. On a re-run it MUST reset the password to the configured one rather than fail. | done |
| FR-INI-02 | `kb init` MUST apply every migration not yet recorded, once each, and report which it applied. | done |
| FR-INI-03 | `kb init` MUST grant each role exactly what it is for (NFR-DEP-05, FR-ADM-04) after the schema exists, and a re-run MUST leave the grants as they were. | done |
| FR-INI-04 | `kb init` MUST write the source configuration from the shipped template when the file is missing, MUST replace an empty directory standing where the file should be, and MUST NOT touch a file that exists. | done |
| FR-INI-05 | `kb init` MUST report a missing required setting by name and create nothing. | done |
| FR-INI-06 | The repository MUST ship the directory the source configuration is written into, so a container running as the operator's own user can create the file there instead of finding a root-owned directory Docker made. | done |

### Deployment — `NFR-DEP` (storage-owned rows)

| id | Requirement | Status |
|---|---|---|
| NFR-DEP-01 | The catalog MUST have its own database instance, on a plain Postgres image: search needs only the `pg_trgm` extension that ships with it. | done |
| NFR-DEP-05 | The query path MUST use a least-privilege database role. | done |
| NFR-DEP-06 | The index MUST be rebuildable from sources; only the gap log and checkpoints require backup. | done |
| NFR-DEP-07 | A completed write MUST be committed: visible to other connections, and surviving the writing connection closing. | done |
| NFR-DEP-09 | Every long-lived process (the scheduler, the admin console, the MCP server) MUST recover from a lost database connection without being restarted: a connection known to be lost MUST be replaced before its next use, and one idle long enough to have been dropped MUST be checked first. A call cut off mid-way MUST fail, not be retried blindly. | done |
| NFR-DEP-10 | Nothing but `kb init` may create the schema, the roles or the grants, and every service that uses the database MUST wait for it to complete successfully before starting. | done |

### Key Entities

Described in full in [data-model.md](data-model.md); terms per
[specs/glossary.md](../glossary.md).

- **Entry row**: the catalog, its shape owned by the domain model (`data`
  JSONB plus the promoted filter columns).
- **Derived index**: the disposable, rebuilt search table.
- **Role**: one of owner, `kb_reader`, `kb_admin` — what a process may
  damage is what it can do.
- **Migration**: an append-only numbered file, recorded once applied.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: `kb init` run twice on a fresh database produces the same
  roles, grants and schema, with the second run reporting no migrations
  (FR-INI-01..03).
- **SC-002**: A `kb_reader` or `kb_admin` insert into any catalog table is
  refused by the database, proven by a test (NFR-DEP-05, FR-ADM-04).
- **SC-003**: After a deleted derived index and a re-sync, search results
  are identical to before (NFR-DEP-06).
- **SC-004**: A long-lived process survives a database connection loss with
  no restart and no duplicate write (NFR-DEP-07, NFR-DEP-09).

## Assumptions

- The database is the deployment's own instance; the repository names no
  managed service (NFR-CFG-05, capability 008).
- "Every service waits for `kb init`" is enforced by the deployment's
  service dependencies (capability 008's compose), not by the application.
- The owner connection is the only one that can create roles; every process
  that needs the schema has run `init` first.
  [NEEDS CLARIFICATION] What is the authoritative set of tables requiring
  backup? Three documents give three different lists (KD-001): the
  requirement names the gap log and checkpoints; the schema's backup section
  covers the gap log, the configuration copy, the revision history and the
  manual records; the operator guide adds manual records and source history.
  `entry_override` — human corrections, not rebuildable from sources —
  appears in none of the three.

## Known Defects and Gaps

### Defects

- **KD-001** (NFR-DEP-06): The backup guidance contradicts itself. The
  requirement says "only the gap log and checkpoints require backup"; the
  schema's operational-state section says the tables under it need backup
  (gap log, configuration copy, revision history, manual records); the
  operator guide names manual records and source history. `entry_override`,
  human corrections that no sync can regenerate, is in none of the lists,
  and neither are the run history or the request queue. Losing the database
  under today's guidance silently loses corrections. Expected: one
  authoritative list, stated once. Status: Scheduled for correction (see
  the clarification under Assumptions).

### Gaps

- **GAP-001** (User Story 4): Nothing prunes or archives anything: the gap
  log, run history and revision history grow forever. Status: Accepted.
- **GAP-002** (User Story 1): Migrations are recorded by name only — no
  checksum — so tampering with a shipped migration file after it was applied
  is undetectable, and a re-run applies nothing new. Status: Accepted.
- **GAP-003** (User Story 1): The `entry.created_at` column and the same
  field inside `entry.data` can desync; readers must pick one and they
  should agree. Status: Accepted.
- **GAP-004** (User Story 4): No CHECK constraints on `entry.data`'s shape —
  the model validates on the way in, the database does not re-check what is
  already stored. Status: Accepted.