<!--
Sync Impact Report: v1.0.0 — initial ratification, 2026-12-17. Every principle
is derived from evidence in this repository, never aspirational: the conventions
in AGENTS.md; the rules tests/test_boundaries.py, tests/test_spec_coverage.py
and tests/test_deployment.py enforce; the database role split in
src/kb/adapters/outbound/sql/grants.sql and grants_admin.sql; and patterns
followed consistently across src/ (frozen pydantic boundary models, the single
write funnel, fail-closed identity). No earlier constitution existed, so there
is nothing to reconcile. Tracked deviations from principles III, VII, IX, X, XII
and XIV are recorded in the Complexity Tracking sections of specs 001, 003,
007 and 008.
-->

# Knowledge Manager Constitution

The rules every specification and every change in this repository obeys.
Requirement keywords (MUST, MUST NOT, SHOULD, MAY) are used as defined in
RFC 2119.

## Core Principles

### I. Dependencies Point Inward Only (NON-NEGOTIABLE)

`adapters → application → domain`, and nothing outward. `domain/` and
`application/` MUST NOT import a database driver, an HTTP client, an MCP
framework, a YAML parser, or a standard-library I/O module; `domain/` MUST NOT
depend on `application/`. Pydantic is allowed inside: it is validation, not
I/O. Everything that talks to the outside world is a port implementation in
`adapters/`, constructed only in the composition root. Enforced by
`tests/test_boundaries.py`, which walks the AST. The point of the layering:
retrieval stays replaceable — search is a use case over the `EntryStore` port,
so a semantic or graph retriever is another adapter and use case, not a
rewrite. (NFR-ARC-01/02)

### II. One Reader of the Environment (NON-NEGOTIABLE)

Only `src/kb/config.py` reads the process environment. Every other module
receives a value, or a mapping from `process_environment()`, as an argument.
One settings class per kind of process (`Settings`, `ProvisionSettings`,
`WebhookSettings`, `AdminSettings`), so each states what it needs. A new
variable belongs in five places: `config.py`, `.env.example` (commented, with
what breaks if it is wrong), `docs/CONFIGURATION.md`, `compose.yaml` (if only
some roles should see it), and a test. The query path gets an explicit variable
list and no env file; only the roles that sync get the env file — a source
credential reachable from the query path is the failure this layout prevents.
(NFR-CFG-01..04; the five-places rule is test-enforced only for `.env.example`
— the rest is tracked in 008.)

### III. Validate at Every Boundary

Data arriving from a source, a model draft, a database row or a JSON payload is
validated by a frozen pydantic model with `extra="forbid"` where it crosses,
and never trusted afterwards. An invalid `Entry` MUST stay impossible to
construct: validation lives in the model's own validators, not in the caller —
in particular, an entry whose document could never be fetched is rejected.
"Findable but unreadable" is the failure this service exists to prevent.
Tracked deviation: the override-merge path can currently produce an effective
entry the model itself would reject (001, KD-001 — scheduled for correction).

### IV. One Funnel for Writes

Every freshness mechanism — scheduled sync, lazy refresh, webhook-driven
refresh, operator-requested sync — reconciles through `ReconcileDocument`. It
is the only code path that builds an `Entry`; no other application code does.
A second write path is how four mechanisms drift into four definitions of an
entry, and is a defect.

### V. The Console Never Writes the Catalog (NON-NEGOTIABLE)

The admin console's database role (`kb_admin`) can read everything and write
only the console's own tables: `form_record`, `kb_source`, append-only
`kb_source_revision`, and the status columns of `sync_request`. Anything that
changes entries — a sync, a purge, retiring a source, publishing a manual
record — is a `sync_request` row, and the scheduler is the one place that
carries it out. A new console action that wants to write an entry is a new
request kind, not a new grant. Enforced by the grants files and proven by
tests; the console holds no source credentials and no response may contain one
(FR-ADM-15).

### VI. No Model on the Query Path

Search and read MUST work when the summarization endpoint is down: the search
use case takes a store and a clock and nothing else. Summarization happens
during sync only. The catalog's answers are pointers and summaries; the
document itself is read live by the client, with the user's own credentials.

### VII. Normalize Both Sides

Any text compared against stored text goes through `domain/text.normalize` on
both sides — stored rows and queries. Changing the normalizer changes stored
data, so it needs a reindex, and the change must say so. Tracked deviation:
the `entry_search.tags` column stores raw tags while every sibling column is
normalized; the query side is raw too, so today's behavior is symmetric, but
the convention is bent (007, Complexity Tracking).

### VIII. Fail Closed

A caller whose identity cannot be established is treated as anonymous, never
as someone else: a resolver that raises must not fail the request, and the
failure is logged. Reading an entry the caller cannot see must give the same
answer as reading an id that does not exist. A source with no visibility row is
invisible to every caller but operators. Roles gate groups, never union with
them. Restricted material must never leak through an error path, a count, or a
result slot.

### IX. Nothing a Model Can Call Writes the Catalog

The MCP tools are read-only against the catalog: entries, kept text, overrides
and checkpoints are written only by the sync mechanisms and the operator
doors. Operational state that a read naturally produces — a gap-log row, a
refresh-queue request — is the tracked exception (003, Complexity Tracking);
it changes no entry and grants no access. Writes belong to the CLI and the
scheduler.

### X. The CLI Speaks One JSON Document

Every invocation prints exactly one JSON document to stdout and exits 0 for
any handled outcome — including a reported error — so scripts never have to
tell "the tool failed" from "the tool reported a failure". Human-facing output
goes to stderr. A genuine bug still raises. Tracked deviation: argument-parser
usage errors (unknown command or argument) exit 2 with usage text on stderr
(003, KD-001, accepted as current behavior).

### XI. The MCP Server Never Raises at the Client

A tool returns a structured error (`{"error": {"type": ..., "message": ...}}`)
rather than raising, so an exception fails the client's whole turn over a
search that was only meant to add context. Everything a model needs to call a
tool correctly is passed explicitly as the tool's description (the framework
takes only a docstring's summary line); per-argument help comes from the
docstring's `Args:` section. A test asserts both, because this is silent when
it regresses.

### XII. Migrations Are Append-Only

A shipped migration file is never edited; a change is a new numbered file.
Grants are not migrations: they live in `sql/grants.sql` and
`sql/grants_admin.sql`, are idempotent, and `kb init` applies them after the
roles exist. Nothing but `kb init` creates roles, schema or grants, and every
service waits for it (NFR-DEP-10). Note: migrations are tracked by filename
only, with no content checksum, so this principle is enforced by convention
(007, GAP).

### XIII. Credentials Are Named, Never Written

`sources.yaml` says *what* to catalog; `.env` holds *how to get in*. The
config file names a credential (`token_env:`), it never contains one, and
resolved secrets are redacted from logs and errors (FR-CFG-04). No response,
log line or error message carries the value of an environment variable, token
or password; a credential is reported only as set or not set (FR-ADM-15,
FR-AUTH-07). Sync's account is a read-only service account's, never a user's:
a client reading the real page later does so as the user.

### XIV. Record Failures; Do Not Raise Them at Loop Boundaries

A bad document is skipped and reported, never fatal: one page without an id
must not end a run over a 900-page space. A failed run is recorded on the run
and the scheduler moves on to the next cadence. A model endpoint that is down
degrades entries to undescribed rather than blocking the catalog. Tracked
deviation: the MCP and scheduler entry points currently leak startup
configuration errors as raw tracebacks instead of a named message (008,
Complexity Tracking).

## Development Workflow

**Source of truth.** The `Accepted` specs under `specs/` define intended
behavior. Code that disagrees with an `Accepted` spec is a defect in one of
the two, resolved explicitly — never by silently editing either. This
repository's retired `docs/SPEC.md` was the former source of truth; its
requirement ids and rows were migrated into `specs/` unchanged.

**Persistence model.** Living spec: `spec.md` is revised first when intended
behavior changes, and the capability's `plan.md`, `data-model.md` and
contracts are brought back in line with it in the same change.

**Change flow**, in this order, in the same change or pull request. The Spec
Kit commands are installed (`.agents/`, exposed to the OpenCode integration as
the `speckit-*` commands); the manual steps are the equivalents:

1. *Specify* — revise the capability's `spec.md`, or create a new numbered
   capability directory. New requirements get new IDs; existing IDs are
   permanent and are never reused or renumbered.
2. *Clarify* — resolve every `[NEEDS CLARIFICATION]` in the affected
   artifacts. Nothing with an open marker is implemented.
3. *Plan* — revise `plan.md`, `data-model.md` and `contracts/`, and pass the
   Constitution Check above. A violation needs a constitution amendment or a
   justified Complexity Tracking entry.
4. *Tasks* — derive `tasks.md`, each task citing the requirement IDs it
   implements. A baseline has no `tasks.md`; it appears with the first change.
5. *Analyze* — check spec, plan and tasks for consistency before implementing.
6. *Implement* — code and tests, with every test citing the requirement IDs
   it proves in a `# Covers: FR-…, NFR-…` comment.
7. *Converge* — confirm the code satisfies the spec, resolve or record
   remaining gaps, and update the Known Defects and Gaps section.

**The executable gate.** `tests/test_spec_coverage.py` makes the spec
executable: it fails when a requirement marked *done* has no test claiming
it, when a test claims an id no spec defines, or when a *planned* or
*deferred* requirement quietly grows tests. The spec-first order within one
change is therefore: spec row → test → code → flip the row's status to
*done*, all in the same commit.

**Change classes.** A new capability or behavior change follows the full flow
above. A defect where the code diverges from an `Accepted` spec changes code
only and closes its `KD-###` entry. An error in the spec itself is corrected
in the spec first. A refactor with no observable behavior change needs no
spec change but must pass the Constitution Check.

**Specification standards.** One numbered directory per capability under
`specs/`; requirement rows carry the status `done`, `partial`, `planned` or
`deferred`; document-level status runs `Draft` → `Accepted` → `Superseded`.
Artifacts are written in a neutral technical register and mention neither the
conversation nor how information was obtained. `spec.md` states behavior,
never code: no file paths, no line numbers, no function bodies.

## Constraints and Standards

- **Quality gates.** `uv run pytest` (unit tests, no services); database
  tests run against `compose.test.yaml` with `TEST_DATABASE_URL` and skip
  without it; the front end gates on `npm test`, `npm run typecheck` and
  `npm run build` inside `frontend/`. There is no CI, linter or formatter
  configured in this repository; do not document or invent one.
- **Service-free by default.** The default test run needs nothing but the
  environment; a test that needs a database belongs in `tests/integration/`.
- **Models over dicts at every boundary** (Principle III). New third-party
  imports go in `pyproject.toml` — `dependencies` if a process imports them,
  the `admin` extra if only the console does — then `uv lock`. The default
  image stays free of the console's extra.
- **Comments explain why, not what.** Non-obvious calls carry their reasoning
  inline; named constants carry the rationale for their value.
- **Commits.** Conventional Commit subjects (`feat:`, `fix:`, `chore:`,
  `docs:`, `test:`); a spec-first change carries its spec rows, tests and
  code in one commit; requirement ids do not appear in commit subjects.
- **Nothing personal or machine-specific is committed.** Only generic,
  reproducible configuration: examples use placeholders (`example.com`,
  `https://api.openai.com/v1`). Before every commit, grep the tracked files
  for personal data (usernames, home paths, keys, tokens, real endpoints,
  company or device names) and fix any hit that is a real value or a real
  name. The repository is self-contained: nothing in it names or depends on
  whatever deploys it (NFR-CFG-05, enforced by `tests/test_deployment.py`).

## Governance

This constitution governs the specs and the code. It is amended first rather
than violated: a change that needs a principle broken amends the principle in
the same change.

**Versioning.** Semantic versioning: MAJOR for a removed or redefined
principle, MINOR for a new principle or section, PATCH for wording.

**Amendment procedure.** Propose the amendment in the change that needs it,
update the Sync Impact Report comment at the top of this file, and bump the
version below. The Complexity Tracking tables in the `plan.md` files are the
standing register of tracked deviations.

**Version**: 1.0.0 | **Ratified**: 2026-12-17 | **Last Amended**: 2026-12-17
