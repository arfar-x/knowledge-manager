# Tasks: Knowledge Graph

**Input**: Design documents from `specs/009-knowledge-graph/` — spec.md
(accepted), research.md, plan.md (D-1…D-9), data-model.md, contracts/.

**Tests are mandatory here, not optional**: the repo's spec-first flow
requires a test with a `# Covers:` claim per requirement before the status
flips to `done`, in the same change. Every implementation task below names
the ids it flips. One atomic commit per story, on the requester's approval.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: can run in parallel (different files, no dependency)
- **[US#]**: the user story the task belongs to (US1 hub, US2 extraction,
  US3 relation door, US4 console)

---

## Phase 1: Foundational (slice 1 infrastructure — blocks all stories)

**Purpose**: the schema, the ports, the domain models and the fakes every
story builds on. No story work begins before this phase is green.

- [x] T001 Migration `003_graph.sql`: `graph_chunk`, `graph_edge`,
  `graph_extraction` per data-model.md —
  `src/kb/adapters/outbound/sql/migrations/003_graph.sql` (append-only
  rules, capability 007; `kb init` applies it)
- [x] T002 [P] Domain models: `Chunk`, `Edge`, `Extraction` —
  `src/kb/domain/graph.py` (frozen pydantic, `extra="forbid"`;
  invalid edge impossible to construct)
- [x] T003 [P] Port `GraphStore` — `src/kb/application/ports/graph_store.py`
  (NFR-GRP-03)
- [x] T004 [P] In-memory `GraphStore` fake — extend
  `tests/application/fakes.py`
- [x] T005 Port-model test: the fake satisfies `GraphStore` by
  `isinstance` — `tests/application/test_ports_models.py`
- [x] T006 Construct the store in the composition root —
  `src/kb/container.py`; `tests/test_boundaries.py` stays green

**Checkpoint**: foundation ready — stories can begin.

---

## Phase 2: User Story 1 — Entity hub and chunks (Priority: P1) 🎯 MVP

**Goal**: "What is Project X?" answered from stored data alone; documents
chunked with positions at sync time. Covers FR-GRP-01…06, FR-CHK-01…05,
NFR-GRP-01 (SC-001, SC-002, SC-004 hub side).

### Tests first — they must fail before implementation

- [x] T007 [P] [US1] Resolution and hub tests: normalization both sides,
  alias matching, facet grouping, fetch hints under search's contract,
  counts, visibility fail-closed, no model at question time —
  `tests/domain/test_graph_resolution.py`,
  `tests/application/test_entity_hub.py`
- [x] T008 [P] [US1] Chunking tests: deterministic 1-based positions,
  adjacency via position, no usable text → no chunks and a reported count —
  `tests/domain/test_chunking.py`
- [x] T009 [US1] Integration: chunks written by the funnel, dropped with
  the entry, rebuild in one transaction —
  `tests/integration/test_graph_store.py`

### Implementation

- [x] T010 [P] [US1] Chunking use case wired into `reconcile_document` —
  `src/kb/application/use_cases/chunk_document.py` (+ funnel wiring;
  FR-CHK-01…05, FR-REL-09 chunk side)
- [x] T011 [P] [US1] Entity resolution + hub use case over ports only —
  `src/kb/application/use_cases/entity_hub.py`
- [x] T012 [US1] Postgres `GraphStore` adapter: `put_chunks`,
  `drop_entry_graph`, `top_nodes`, `neighbors`, `rebuild_all` —
  `src/kb/adapters/outbound/postgres_graph.py` (depends T010, T011 shapes)
- [x] T013 [US1] MCP tool `kb_entity`: explicit `description=`, `Args:`
  help, structured errors — `src/kb/adapters/inbound/mcp_server.py`
  (contracts/mcp-tools.md)
- [x] T014 [US1] Amend FR-MCP-01's "exactly two tools" row in
  `specs/003-front-doors/spec.md` for the graph tools (D-6: the spec
  records the exception, in this change)
- [x] T015 [US1] Flip to `done`: FR-GRP-01…06, FR-CHK-01…05, NFR-GRP-01 —
  each with its `# Covers:` claim from T007–T009

**Checkpoint**: US1 fully functional and testable alone — the anchor
question ships before the model exists.

---

## Phase 3: User Story 2 — Typed relations at sync time (Priority: P2)

**Goal**: the write path behind the one funnel. Covers FR-REL-01…05,
FR-REL-07, FR-REL-08, FR-REL-04, NFR-GRP-02 (SC-003, SC-004).

### Tests first

- [x] T016 [P] [US2] Extraction tests: vocabulary rejection counted,
  endpoint resolution (unresolved → rejected, never stored), cache
  hit/miss by `(entry_id, content_hash, vocab_version)`, idempotent
  re-sync, one bad document skipped and reported —
  `tests/application/test_extraction.py`
- [x] T017 [US2] Integration: rebuild reproduces the graph — deterministic
  layers byte-exact, model edges exact per unchanged version, cache reused —
  `tests/integration/test_graph_store.py` (extends T009's file)

### Implementation

- [x] T018 [P] [US2] **Instructor evaluation (D-5)**: evaluate against the
  hand-written JSON retry in `llm_summarizer.py`; the verdict (adopt for
  the extraction call or keep hand-written) is recorded in plan.md before
  T020 is written. Evaluation only — no adoption commitment.
- [x] T019 [P] [US2] Vocabulary configuration in `sources.yaml` with
  EditSources validation — `config/sources.yaml` schema +
  `adapters/outbound/sources_editor.py` (FR-REL-02; no new env vars, so
  the five-places rule does not apply; a config test does)
- [x] T020 [US2] Triple validation + extraction use case with the cache,
  inside `reconcile_document` — `src/kb/domain/graph.py` (validation),
  `src/kb/application/use_cases/extract_relations.py` (+ funnel wiring;
  depends T018's verdict, T019's vocabulary)
- [x] T021 [US2] Adapter: `put_edges` (replaces the entry's provenance
  edges), `put_extraction` / `get_extraction` /
  `prune_stale_extractions` — `postgres_graph.py`
- [x] T022 [US2] Flip to `done`: FR-REL-01…05, FR-REL-07, FR-REL-08,
  FR-REL-04, NFR-GRP-02

**Checkpoint**: the graph holds typed edges with provenance; rebuild is
proven; the model never touches a query path.

---

## Phase 4: User Story 3 — Relation questions through a read-only door (Priority: P3)

**Goal**: the agent's second graph tool. Covers FR-REL-06, FR-CHK-03,
FR-CHK-06, NFR-GRP-06 (SC-002 full, SC-005).

### Tests first

- [x] T023 [P] [US3] Door tests: both-endpoints visibility, compact
  context with catalog links and fetch hints, chunk excerpts not whole
  documents, depth and limit caps —
  `tests/application/test_kb_related.py`,
  `tests/integration/test_graph_store.py` (visibility matrix)

### Implementation

- [x] T024 [US3] Relation-retrieval use case + MCP tool `kb_related`
  (contracts/mcp-tools.md; verify T014's FR-MCP-01 amendment covers it) —
  `src/kb/application/use_cases/`, `src/kb/adapters/inbound/mcp_server.py`
- [x] T025 [US3] Flip to `done`: FR-REL-06, FR-CHK-03, FR-CHK-06,
  NFR-GRP-06

**Checkpoint**: both question classes answerable through read-only doors.

---

## Phase 5: User Story 4 — Console: read-only view (Priority: P2)

**Goal**: the operator's read-only door. Covers FR-GRV-01…04
(SC-006, SC-007). The view can start as soon as US1 lands; typed relations
need US2's edges.

### Tests first

- [x] T026 [P] [US4] Admin API tests: top nodes, node detail, bounded
  relations, chunks, **and the route-set assertion — every `/api/graph/*`
  route is GET, no full-graph route exists** (FR-GRV-01, FR-GRV-04,
  SC-006, SC-007) — `tests/integration/test_admin_graph.py`
- [x] T027 [P] [US4] Grants test: the admin role holds no write grant on
  any graph table — the FR-GRV-04 proof, landing with the feature
  (extends the console's grants test)

### Implementation

- [x] T028 Grants: read on the graph tables for the query and admin roles,
  write for the sync role — `src/kb/adapters/outbound/sql/grants.sql`,
  `grants_admin.sql` (idempotent; `kb init` applies)
- [x] T029 Admin routes per contracts/admin-routes.md —
  `src/kb/adapters/inbound/admin/` (async handlers; session rules from
  capability 006 apply; GET only)
- [x] T030 [P] CLI verb `kb graph rebuild` — one JSON document (X);
  the ops path after a vocabulary or chunking change (D-8) —
  `src/kb/adapters/inbound/cli.py`
- [x] T031 Frontend: `frontend/src/features/graph/` — top-nodes overview,
  node detail with bounded relations and chunks; plain SVG/CSS, no graph
  library (D-9's `shortcut:`); `npm test`, `npm run typecheck`,
  `npm run build` green
- [x] T032 [US4] Flip to `done`: FR-GRV-01…04

**Checkpoint**: all four stories independently functional.

---

## Phase 6: Polish & Cross-Cutting

- [x] T033 [P] Glossary: entity, facet, chunk, edge —
  `specs/glossary.md`
- [x] T034 [P] Docs: operator guide (fixing graph facts in the sources,
  rebuild after config changes), configuration reference (vocabulary in
  `sources.yaml`), README layout — `docs/`, `README.md`
- [x] T035 [P] End-to-end: an entity question and the console graph view in
  `e2e/run.py` (needs Docker + Chromium)
- [x] T036 Full gates: `uv run pytest`, DB suite with `TEST_DATABASE_URL`
  (`docker compose -f compose.test.yaml up -d --wait`), frontend gates;
  personal-data grep before every commit (AGENTS.md)

---

## Dependencies & Execution Order

- **Phase 1** blocks everything — schema, ports, models, fakes.
- **US1** depends on Phase 1 only. **US2** depends on US1 (the funnel and
  the store exist). **US3** depends on US2 (edges to serve). **US4**'s view
  depends on US1; typed relations in the detail panel need US2 — the phase
  can split around that if capacity allows, but D-1 decided sequential.
- Within a story: tests fail first, then domain, then use case, then
  adapter, then door, then the status flips — the flip and the `# Covers:`
  claims land in the same change as the implementation (constitution).
- `tests/test_spec_coverage.py` is the referee: a `done` row without a
  test claim, or a claim for an id no spec defines, fails the build.

## Parallel Opportunities

- T002/T003/T004 (models, port, fake) after T001's shape is fixed.
- T007/T008 (test files) together; T016/T018/T019 together.
- T026/T027 together; T030/T031 touch different trees.
- Frontend (T031) and backend routes (T029) share only the contract.

## Implementation Strategy

**MVP first**: Phase 1 → US1 → stop and validate — the anchor question
works with no model, no graph database, no console. Then US2 → US3 → US4,
each story independently shippable and committed as one atomic change.

## Notes

- New third-party imports (only if T018 adopts `instructor`) go in
  `pyproject.toml` + `uv lock`; the default image stays free of the
  console's extras.
- No new environment variables are expected: the vocabulary lives in
  `sources.yaml`, the model endpoint is the summarizer's.
- Commit after each story, on the requester's approval; never commit
  without the personal-data grep.
