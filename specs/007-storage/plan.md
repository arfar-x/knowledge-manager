# Implementation Plan: Storage

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/007-storage/spec.md`

## Summary

One Postgres instance, one schema whose entry shape is owned by pydantic
rather than SQL, three least-privilege roles, and `kb init` — the one
idempotent operation that provisions all of it. The store is one connection
per process behind a resilience wrapper; the derived search table is rebuilt
by one function, never patched; the grants files are the enforcement of the
layering rules at the database.

## Technical Context

**Language/Version**: Python 3.12+

**Primary Dependencies**: `psycopg` (binary) — the only database driver, and
only in adapters. SQL files ship as package resources.

**Storage**: Postgres with `pg_trgm`. Migrations are numbered files under
`sql/migrations/`, applied in order by `kb init` and recorded by name in
`schema_migration`. Grants are idempotent files applied after the roles
exist — not migrations.

**Testing**: pytest. Unit tests use the in-memory fakes (no database); the
schema, grants and connection behavior are proven in `tests/integration/`
against a real Postgres (skipped unless `TEST_DATABASE_URL` is set),
including the role-refusal tests (NFR-DEP-05, FR-ADM-04).

**Target Platform**: Linux server; the database is its own compose service
(capability 008) on a plain Postgres image.

**Project Type**: Outbound adapter (the store) plus the provisioning
operation.

**Performance Goals**: Search needs only `pg_trgm` and the derived index;
reconciliation's hot query ("everything this source still owns") has a
partial index.

**Constraints**: Constitution XII (migrations append-only). NFR-DEP-10 —
nothing but `kb init` creates schema, roles or grants.

**Scale/Scope**: One schema, fifteen tables, two shipped migrations.

## Constitution Check

- **I. Dependencies point inward only**: psycopg lives in the outbound
  adapter; the boundary test forbids it elsewhere. Holds.
- **III. Validate at every boundary**: rows crossing into the domain are
  validated by the entry model on read (`Entry.model_validate(data)`); the
  database adds no CHECK constraints on `data`'s shape (GAP-004 — the model
  is the schema).
- **XII. Migrations Are Append-Only**: a shipped file is never edited; a
  change is a new numbered file. Holds — with the recorded gap that no
  checksum detects post-hoc tampering (GAP-002).

## Project Structure

### Documentation (this feature)

```text
specs/007-storage/
├── spec.md
├── plan.md                  # This file
└── data-model.md            # the full schema, roles and grants
```

### Source Code (repository root)

```text
src/kb/adapters/outbound/
├── postgres_store.py        # the EntryStore implementation; migrate()
├── postgres_connection.py   # the resilience wrapper (NFR-DEP-09)
├── postgres_runs.py         # run records, heartbeat
├── postgres_sources.py      # configuration copy and revisions
├── postgres_forms.py        # manual records
├── provisioning.py          # kb init: roles, migrations, grants, scaffold
└── sql/
    ├── migrations/          # 001_schema.sql, 002_source_visibility_roles.sql
    ├── grants.sql           # kb_reader (idempotent)
    └── grants_admin.sql     # kb_admin (idempotent)
src/kb/resources/sources.yaml.example  # the template init writes

tests/
├── integration/             # real Postgres: schema, grants, connection loss
└── test_boundaries.py       # psycopg stays in adapters
```

**Structure Decision**: One store module per concern's data, one connection
per process shared by all of them — "one connection per process, not one per
concern."

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| None required. The schema's two ideas (model-owned entry shape, derived search) are the plan, not deviations. | — | — |

The one tracked weakness — `entry_override` missing from every backup list
(KD-001) — is a documentation defect, not a structural one; the fix is one
authoritative list, recorded in the spec.