# Implementation Plan: Admin Console

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/006-admin-console/spec.md`

## Summary

A Starlette API and a React single-page app, deployed as their own image off
their own compose profile. The API is async handlers over read-only ports
plus three write paths that never touch the catalog: manual records, the
two-step configuration edit, and request rows. The database role makes the
"never writes the catalog" rule a fact rather than a convention, and a test
asserts the grants. Authentication is the shared token, or the provider when
SSO variables are set — same console, two doors (capability 005).

## Technical Context

**Language/Version**: Python 3.12+ (API), Node 22+ (frontend, Vite + React).

**Primary Dependencies**: `starlette` + `uvicorn` (API), `ruamel.yaml`
(round-trip configuration editing — comments and `${VAR}` placeholders),
`authlib` + `itsdangerous` (SSO flow — capability 005), `joserfc` (error-class
conversion), all in the `admin` extra. The frontend is plain React with no
component library beyond what Vite scaffolds.

**Storage**: Writes only to `form_record`, `kb_source_revision`,
`sync_request`; reads everything. The `kb_admin` role's grants are the
enforcement (capability 007).

**Testing**: pytest against the app with in-memory fakes and a temporary
configuration file; one test proves the admin grants cannot write catalog
tables; the frontend runs `npm test`, typechecks and builds. SSO tests stub
the three network points (capability 005's plan).

**Target Platform**: Linux server; its own image target so the default image
carries neither the web app nor the extra dependency (NFR-DEP-11,
capability 008).

**Project Type**: Inbound adapter (Starlette) plus frontend; handlers are
`async` on purpose — one event-loop thread, one database connection — with
anything slow that touches no database (a model call) going to a worker
thread.

**Performance Goals**: None measured; the console is an operator tool.

**Constraints**: Constitution V (the console never writes the catalog) is
the load-bearing one here. Constitution XIII: no credential value in any
response (FR-ADM-15).

**Scale/Scope**: One console per deployment; a few dozen routes.

## Constitution Check

- **V. The Console Never Writes the Catalog (NON-NEGOTIABLE)**: the role
  cannot; every catalog-changing action is a `sync_request` row the
  scheduler carries out. Holds — and a test proves the grant.
- **III. Validate at every boundary**: payloads are validated with the
  scheduler's own models before preview; records are validated as they are
  saved; the apply carries the preview's fingerprint. Holds. One tracked
  deviation: the `form` purge/retire guard lives in the handlers, not where
  every path passes (KD-001) — recorded in Complexity Tracking.
- **XIII. Credentials Are Named, Never Written**: the console holds no
  source credentials; what it knows comes from the heartbeat as names and
  yes/no (FR-ADM-15). Holds.

## Project Structure

### Documentation (this feature)

```text
specs/006-admin-console/
├── spec.md
├── plan.md                  # This file
├── data-model.md            # records, sessions, the two-step edit
└── contracts/
    └── routes.md            # every route, its rules, its guards
```

### Source Code (repository root)

```text
src/kb/adapters/inbound/admin/
├── app.py                   # routes, handlers, the guards
├── auth.py                  # session cookie, CSRF, login throttle
├── sso.py                   # the provider flow (capability 005)
├── views.py                 # response shaping
└── __main__.py              # the service's entry point
src/kb/adapters/outbound/
├── form_source.py           # the built-in source (capability 002)
└── sources_editor.py        # round-trip edits, revisions
frontend/                    # the React app

tests/adapters/              # API tests, grants test, SSO tests
```

**Structure Decision**: The console is one inbound adapter; the pieces it
reuses (forms service, editor, request queue) are application use cases it
calls, never code it owns.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| Constitution V, bounded: the `form` purge/retire guard lives in the console's handlers, not in the request queue or scheduler (KD-001) | The guard is a business rule about manual records ("always kept readable, retired one by one"); the queue is generic. | Moving the guard into the request use case is the scheduled correction — one check where every path passes. |