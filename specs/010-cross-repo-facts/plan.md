# Implementation Plan: Cross-Repo Facts

**Date**: 2026-12-18 | **Spec**: [spec.md](spec.md) | **Research**: [research.md](research.md)

**Input**: Feature specification from `specs/010-cross-repo-facts/spec.md`

## Summary

The capability indexes code repositories at sync time: a structural code map
per repository and commit (extracted by a swappable extractor tool, structure
never code text), a derived code graph beside it — symbol structure from the
extractor plus a deterministic recovery pass that recovers endpoints, jobs
and cross-repo call edges — one `system` catalog entry per indexed repository
through the write funnel, and read-only doors that answer the impact question
by a bounded, visibility-filtered walk. The semantic half — facts with a
correction-feedback pipeline, and the flow/event-trace answers — rides the
same layers and is phased after the deterministic slice. No model on any
query path; every derived row is rebuildable; visibility reuses capability
005's source model unchanged.

## Technical Context

**Language/Version**: Python 3.12+.

**Primary Dependencies**: pydantic for the boundary models. The extractor is
a subprocess CLI (`graphify`, pinned at deploy time) behind a port — no new
Python dependency, so the default image stays lean; its output schema never
leaks past the adapter (the spec's assumption). The deterministic recovery
pass (route registrations, contract artifacts, URL literals) is hand-written
regex/parse code in the adapter — the spike proved the extractor alone drops
URL literals and endpoint declarations.

**Storage**: plain Postgres tables, one new numbered migration
(`sql/migrations/005_*.sql`, append-only): `code_map`, `code_node`,
`code_edge`, `fact`, `review_decision`. All derived, all rebuildable; grants
follow the graph tables' pattern (query role SELECT, the sync connection
writes). A graph database stays out of scope (NFR-CRF-04, research.md).

**Testing**: pytest; use cases against in-memory fakes in
`tests/application/fakes.py`; the stores proven in `tests/integration/` with
`TEST_DATABASE_URL`; `tests/test_spec_coverage.py` enforces the planned→done
flow on every FR-CGR/FR-SYS/FR-FCT/FR-COR/FR-ANS/NFR-CRF id. The recovery
pass is proven against fixture repo trees, not a live GitLab.

**Target Platform**: Linux server; extraction runs inside the scheduler
process (the only process with source credentials and a writable role).

**Project Type**: library at the core, consumed by the scheduler, the CLI and
the MCP server.

**Performance Goals**: answers wait on nothing but the catalog database
(NFR-CRF-01); extraction cost scales with repos and commits, never with
catalog size (NFR-CRF-02).

**Constraints**: no model on the query path (VI); fail-closed visibility
(VIII); one write funnel for entries (IV); nothing a model can call writes
(IX); migrations append-only (XII); failures recorded, never raised at the
run boundary (XIV).

**Scale/Scope**: 10³–10⁴ nodes per repository (spike: 1,377–16,174); sparse
cross-repo edges; bounded walks (depth and result caps).

## Constitution Check

- **I. Dependencies point inward only**: the code graph, the gateway and the
  extractor are ports in `application/ports/`, implemented in
  `adapters/outbound/`, constructed in the composition root; matching,
  walk-ordering and fact-key rules are pure `domain/`. The boundary test
  enforces it — `domain/` and `application/` gain no I/O import.
- **III. Validate at every boundary**: the extractor's output is validated
  into frozen pydantic drafts (`extra="forbid"`) where it crosses the
  adapter; an invalid draft is impossible to store. Fact kinds come from the
  console-managed vocabulary; out-of-vocabulary kinds are rejected and
  counted, never stored.
- **IV. One funnel for writes**: the `system` entry is a `SourceDocument`
  fed to `ReconcileDocument` — the only code path that builds an `Entry`.
- **V. The console never writes the catalog**: review actions are
  `sync_request` rows the console may write (the established pattern); the
  scheduler is the only process that touches generated data. The admin role
  holds no write grant on any code-graph, fact or decision table (SC-008).
- **VI. No model on the query path**: every answer tool assembles stored
  data; the model is consulted at sync only (fact inference, phase 2).
- **VIII. Fail closed**: a row the caller cannot see reads not-found, never
  flagged; a walk stops at the visibility boundary and the invisible part
  never appears (FR-CGR-06, FR-ANS-04).
- **IX. Nothing a model can call writes**: the new MCP tools are read-only;
  the only writers are the sync funnel and the scheduler's request handling.
- **XII. Migrations are append-only**: one new numbered file.
- **XIV. Record failures; do not raise them at loop boundaries**: one repo's
  extraction failure is reported and skipped; the run finishes.

No violations; Complexity Tracking is empty.

## Decisions and why

Plan-level decisions; the design decisions D-1…D-10 are in research.md and
stand. Research's open questions are answered here or recorded as
implementation decisions.

**P-1 — Extractor shipping: subprocess CLI behind a port, no new Python
dependency.** The port `CodeExtractor` returns a validated draft; the
adapter runs the `graphify` CLI on a materialized checkout, parses and
validates its `graph.json`, and the tool's schema stops at the adapter
boundary. The command is absent at worst → a typed "extraction unavailable"
error, recorded per repo, never fatal. Deploy pins the tool version in the
server image. *Why*: ~109 transitive dependencies (tree-sitter grammars)
would bloat the default image for an optional layer; the spike ran the CLI
in exactly this shape; "the specific tool is an implementation detail"
(spec assumptions) is then literally true — swapping the tool is a new
adapter.

**P-2 — Recovery pass lives in the extractor adapter, matching happens at
build time.** The spike proved the extractor drops URL literals in route
decorators and carries no HTTP semantics: `graph.json` nodes are files,
functions, classes and modules; edges are calls/imports/references with
file+line evidence. So the adapter, which alone sees the checkout, also runs
the deterministic recovery pass: route registrations → `endpoint` nodes
(FR-CGR-04), task decorators → `job` nodes, path-like string literals at
call sites → recorded url references. Cross-repo matching — a url reference
against every indexed repository's endpoints — happens in the use case at
graph-build time, when all repos are known; a match becomes a cross-repo
`call` edge with evidence on both sides. Normalization: parameter segments
(`{id}`, `${id}`, `:id`) collapse to `*` on both sides; concrete-vs-
parameter mismatches do not match (a missed edge, never a wrong one).

**P-3 — Extraction piggybacks on the sync run, keyed by the checkpoint.**
After a successful, non-dry-run sync of a GitLab source with
`extract_code: true`, the scheduler hands the run's checkpoint (per-project
head SHAs, already fetched) to the `IndexRepositories` use case. A project
whose checkpointed commit equals the stored `code_map` commit is skipped
before any fetch — zero extraction, zero row rewrites (FR-CGR-01, SC-002,
proven by call counts on the ports). A new commit: fetch the archive at that
commit, extract, store the map, and replace the project's graph rows — the
rows replaced in one transaction, so a reader sees the old layer or the new
one, never half (FR-CGR-05). The checkpoint — not a second head-fetch path — is
the head source; the gateway's `head()` is the fallback for projects absent
from it.

**P-4 — Gateway: one outbound adapter, two methods.** `CodeGateway`
(`head`, `archive`) implemented against the GitLab API — the same read-only
token and endpoints the document sync already uses (archive endpoint for the
whole tree, no git binary). A separate adapter from the document source
because the `KnowledgeSource` port is document-shaped; sharing the token
lookup via `source_factory`'s environment mapping, never the credentials
themselves (sources.yaml keeps naming the variable).

**P-5 — Node and edge kinds: a floor, not a ceiling.** FR-CGR-02 says the
graph "MUST hold" the structural kinds — endpoint, job, queue, event, topic,
producer, consumer, service — and the user stories' walks run over symbols
too ("what calls, imports or consumes a given path, endpoint or **symbol**").
So the domain model's kind set is the structural kinds plus the symbol kinds
the extractor produces (file, function, class, module, external); the
structural kinds are what the recovery pass and phase-2 inference fill.
Rationale nodes (docstring text) are dropped — they carry text, not
structure. Edges pass the extractor's relations through as their kind,
except `rationale_for` (dropped with rationale nodes); the recovery pass
adds `route` and the cross-repo `call` edges.

**P-6 — Visibility: the source's row, no new concept.** A code-graph row is
visible exactly when its repository's source is visible (FR-CGR-06) — the
`source_visibility` predicate capability 005 established, applied per row
and per hop. A cross-repo edge is visible when both ends' sources are (the
FR-REL-06 pattern). A fact is visible when every repository it names is
visible. The SQL predicate is the same `_visible_sql` shape the graph store
uses; invisible reads as not-found, never denied.

**P-7 — Walk bounds: depth 5, results 200, cycle-safe.** Module constants in
the use case (not env vars — no new configuration surface): BFS with a
visited set terminates on cycles; a level cap and a total-result cap bound
the exploration; the answer marks direct vs transitive hops and reports
truncation (FR-ANS-01, FR-ANS-05). The tool's `depth`/`limit` arguments may
only lower the caps.

**P-8 — Fact key and decision clearing.** `fact_key` = hash of
(kind, subject, object) — stable across evidence moves and regenerations
(FR-FCT-03). A decision stores the evidence version (commit + blob identity)
it was made against; on read, a decision whose evidence version no longer
matches the fact is not applied (FR-COR-04: pending is the absence of an
applied decision). At index time, facts whose evidence paths intersect the
commit's changed paths get their decisions cleared eagerly (FR-FCT-04) —
the compare endpoint already serves the changed-path list to this adapter.

**P-9 — Review actions: sync-queue request kinds, instructions never
persist.** New `RequestKind` values carry the review decision (FR-COR-02);
the scheduler is the only process that writes decisions. A correction's
instructions travel in the request payload, are used for exactly one
re-extraction round, and are blanked from the payload when the request
finishes — the history keeps that a correction happened, never the text
(FR-COR-03). `correct` stores the operator's correction beside the fact and
triggers that one round; `reject` leaves the generated row intact (FR-COR-
04). SC-008's "every route is a safe method" governs the routes over
generated data (all reads); the review-action routes write only
`sync_request`, the table the console may write, exactly as source requests
do today — the hard guarantee is the grant test: the admin role holds no
write grant on any code-graph, fact or decision table.

**P-10 — `extract_code` is a per-source flag, default off.** One new field
on the GitLab source config; no new source kind, no new adapter for fetching
documents (FR-SRC-06's "one adapter, one config entry" holds a fortiori).
Default off means existing deployments behave identically until an operator
turns it on. The flag is validation-checked like the rest of the source
config; the console's sources editor keeps round-tripping it with comments.

## Project Structure

### Documentation (this feature)

```text
specs/010-cross-repo-facts/
├── spec.md              # requirements (accepted)
├── research.md          # design decisions D-1…D-10 and spike evidence
├── plan.md              # this file
├── data-model.md        # tables, the code-graph picture, ports
├── contracts/           # mcp-tools.md, admin-review.md
└── tasks.md             # dependency-ordered task list
```

### Source Code (repository root)

```text
src/kb/
├── domain/
│   └── code_graph.py        # CodeNode/CodeEdge/Fact/Decision drafts + keys
├── application/
│   ├── ports/
│   │   ├── code_gateway.py  # head + archive (P-4)
│   │   ├── code_extractor.py# extract a checkout -> draft (P-1)
│   │   └── code_graph_store.py # the derived layer's read/write port
│   └── use_cases/
│       ├── index_repositories.py  # sync-time indexing (P-3)
│       └── impact.py              # bounded walk + answer assembly (P-7)
└── adapters/
    ├── inbound/
    │   ├── mcp_server.py    # kb_impact (contracts/mcp-tools.md)
    │   └── scheduler.py     # indexing hook + review-request handling
    └── outbound/
        ├── gitlab_code_gateway.py # archive/head over the GitLab API
        ├── graphify_extractor.py  # CLI + recovery pass (P-2)
        └── postgres_code_graph.py # the store; sql/migrations/005_*.sql
frontend/                    # phase 2: the review queue view
tests/
├── application/             # fakes extended; indexing + walk tests
├── domain/                  # kind validation, fact keys, matching rules
└── integration/             # store rebuild + visibility + grants
```

**Structure Decision**: the existing layered layout, unchanged — a new
capability adds files to it, never directories beside it.

## Complexity Tracking

No violations to track.