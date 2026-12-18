# Tasks: Cross-Repo Facts

**Input**: Design documents from `specs/010-cross-repo-facts/` — spec.md
(accepted), research.md (D-1…D-10), plan.md (P-1…P-10), data-model.md,
contracts/.

**Tests are mandatory here, not optional**: the repo's spec-first flow
requires a test with a `# Covers:` claim per requirement before the status
flips to `done`, in the same change. Every implementation task below names
the ids it flips. One atomic commit per story, on the requester's approval.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: can run in parallel (different files, no dependency)
- **[US#]**: the user story the task belongs to (US1 map, US2 structural
  impact, US3 facts + review, US4 the three questions)

---

## Phase 1: Foundational (blocks all stories)

**Purpose**: the schema, the ports, the domain models and the fakes every
story builds on. No story work begins before this phase is green.

- [x] T001 Migration `005_code_graph.sql`: `code_map`, `code_node`,
  `code_edge`, `fact`, `review_decision` per data-model.md —
  `src/kb/adapters/outbound/sql/migrations/005_code_graph.sql` (append-only
  rules, capability 007; `kb init` applies it)
- [x] T002 [P] Domain models — `src/kb/domain/code_graph.py`:
  `CodeNodeDraft`, `CodeEdgeDraft`, `UrlRef`, `CodeMapDraft`, `FactDraft`,
  `Decision` (frozen pydantic, `extra="forbid"`; kind/relation single-token
  validators; stable `fact_key`; invalid draft impossible to construct)
- [x] T003 [P] Port `CodeGateway` (`head`, `archive`) —
  `src/kb/application/ports/code_gateway.py` (plan P-4)
- [x] T004 [P] Port `CodeExtractor` (`extract` → `CodeMapDraft`, typed
  unavailable error) — `src/kb/application/ports/code_extractor.py`
  (plan P-1)
- [x] T005 [P] Port `CodeGraphStore` (write side: `replace_map`,
  `get_map_commit`, `replace_graph`, `clear_project`, `rebuild_all`; read
  side declared here, proven in US2) —
  `src/kb/application/ports/code_graph_store.py` (NFR-CRF-03)
- [x] T006 [P] In-memory fakes: `FakeCodeGateway`, `FakeCodeExtractor`,
  `FakeCodeGraphStore` — extend `tests/application/fakes.py`
- [x] T007 Port-model test: the fakes satisfy the protocols by `isinstance`
  — `tests/application/test_ports_models.py`
- [x] T008 Container wiring + grants — `src/kb/container.py`;
  `sql/grants.sql` (SELECT on the five tables for the query role) and
  `sql/grants_admin.sql` (SELECT for admin, **no write grant**); the admin
  no-write-grant assertion lands here (SC-008 grant side)

**Checkpoint**: foundation ready — stories can begin.

---

## Phase 2: User Story 1 — Map a repository (Priority: P1) 🎯 MVP

**Goal**: sync extracts a per-commit code map, builds the code graph, and
anchors each repository with one `system` entry. Covers FR-CGR-01…03,
FR-CGR-05…06, FR-SYS-01…02, NFR-CRF-02, NFR-CRF-04 (SC-001, SC-002).

### Tests first — they must fail before implementation

- [x] T009 [P] [US1] Indexing tests: unchanged commit → zero extraction,
  zero rewrites (call counts on the ports, SC-002); new commit → map and
  graph replaced; one repo's failure reported and skipped, the run finishes;
  the `system` entry comes out of the funnel with the right type, location
  and external id — `tests/application/test_index_repositories.py`
- [x] T010 [P] [US1] Domain tests: draft validation (invalid node/edge/
  draft impossible), `fact_key` stability, kind floor —
  `tests/domain/test_code_graph.py`
- [x] T011 [US1] Integration: `replace_graph` in one transaction (old layer
  or new, never partial), rebuild reproduces the layer exactly on plain
  tables (SC-001, NFR-CRF-04), visibility matrix — a row is visible exactly
  when its source is (FR-CGR-06) — `tests/integration/test_code_graph_store.py`

### Implementation

- [x] T012 [P] [US1] GitLab gateway adapter: `head`, `archive` over the
  API (read-only token via `source_factory`'s environment lookup) —
  `src/kb/adapters/outbound/gitlab_code_gateway.py`
- [x] T013 [P] [US1] Extractor adapter: subprocess CLI + `graph.json`
  parse/validate + symbol-kind mapping, rationale nodes dropped (plan
  P-5) — `src/kb/adapters/outbound/graphify_extractor.py`
- [x] T014 [US1] Postgres store adapter, write side: `replace_map`,
  `get_map_commit`, `replace_graph` (delete+insert per project in one
  transaction), `clear_project`, `rebuild_all` —
  `src/kb/adapters/outbound/postgres_code_graph.py` (depends T009's shapes)
- [x] T015 [US1] `IndexRepositories` use case over ports only (plan P-3):
  checkpoint-keyed skip, archive → extract → store, changed-path handling
  hook for phase 2, `system` `SourceDocument` through `ReconcileDocument` —
  `src/kb/application/use_cases/index_repositories.py`
- [x] T016 [US1] Config + scheduler hook: `extract_code` flag on the
  GitLab source config (default off, plan P-10), console sources-editor
  round-trip, and the scheduler runs indexing after a successful non-dry
  run — `src/kb/sources_config.py`, `src/kb/adapters/outbound/sources_editor.py`,
  `src/kb/adapters/inbound/scheduler.py`; a config test covers the flag
- [x] T017 [US1] Flip to `done`: FR-CGR-01, FR-CGR-02, FR-CGR-03,
  FR-CGR-05, FR-CGR-06, FR-SYS-01, FR-SYS-02, NFR-CRF-02, NFR-CRF-04 —
  each with its `# Covers:` claim from T009–T011

**Checkpoint**: US1 fully functional and testable alone — deterministic, no
model, no review loop.

---

## Phase 3: User Story 2 — Ask what a path touches (Priority: P1)

**Goal**: endpoints recovered deterministically; the bounded, visibility-
filtered walk answers the structural impact question. Covers FR-CGR-04,
FR-CGR-07, FR-ANS-01, FR-ANS-04…06, NFR-CRF-01, NFR-CRF-03, and FR-ANS-02
to `partial` (grouping + teams; conditions surface with phase 2's facts)
(SC-003, SC-004, SC-007 structural side).

### Tests first

- [x] T018 [P] [US2] Recovery-pass tests: route registrations per language
  fixture → `endpoint` nodes with evidence; task decorators → `job` nodes;
  path-like literals at call sites recorded as url references; matching
  normalizes parameter segments both ways and never matches concrete-
  against-parameter — `tests/adapters/test_recovery_pass.py`
- [x] T019 [P] [US2] Walk tests: direct vs transitive marking, cycle
  termination, depth and result caps, per-project grouping with owning
  teams, visibility at every hop (invisible hop reads not-found, never
  revealed — SC-003), truncation reported —
  `tests/application/test_impact.py`
- [x] T020 [US2] Integration: the walk SQL over real Postgres with the
  visibility matrix and a cyclic graph — extends
  `tests/integration/test_code_graph_store.py`

### Implementation

- [x] T021 [US2] Recovery pass in the extractor adapter (route scan, job
  scan, url references — plan P-2) and cross-repo matching in the build
  path (url references against every indexed repository's endpoints;
  evidence on both sides) — `graphify_extractor.py`,
  `index_repositories.py` (FR-CGR-04)
- [x] T022 [US2] Store read side: `find_targets` and the bounded walk with
  the `_visible_sql` predicate at every hop — `postgres_code_graph.py`
  (FR-CGR-07, NFR-CRF-03)
- [x] T023 [US2] Impact use case: BFS over the walk port, caps as module
  constants (plan P-7), grouping, team attachment —
  `src/kb/application/use_cases/impact.py` (FR-ANS-01, FR-ANS-02 partial,
  FR-ANS-04, FR-ANS-05)
- [x] T024 [US2] MCP tool `kb_impact` per contracts/mcp-tools.md —
  `src/kb/adapters/inbound/mcp_server.py` (FR-ANS-06; description rules
  from capability 003)
- [x] T025 [US2] Flip: FR-CGR-04, FR-CGR-07, FR-ANS-01, FR-ANS-04,
  FR-ANS-05, FR-ANS-06, NFR-CRF-01, NFR-CRF-03 to `done`; FR-ANS-02 to
  `partial`

**Checkpoint**: the impact question's skeleton ships on the deterministic
layer alone.

---

## Phase 4: User Story 3 — Infer facts and review them (Priority: P2)

**Goal**: the semantic layer and its human loop. Covers FR-FCT-01…05,
FR-COR-01…05 (SC-005, SC-006, SC-008).

### Tests first

- [x] T026 [P] [US3] Inference tests: explicit-grade facts from a contract
  artifact stay live without review; doubtful inferred facts enter the
  queue with evidence and confidence; out-of-vocabulary kinds rejected and
  counted; `fact_key` stable across re-inference —
  `tests/application/test_fact_inference.py`
- [x] T027 [P] [US3] Correction-pipeline tests: decision survives
  rebuild; applied on read; evidence move clears (eager at index time and
  the read guard); reject leaves the row intact; correct's instructions run
  once and are blanked from the request payload; pending = no applied
  decision — `tests/application/test_review_pipeline.py`
- [x] T028 [US3] Integration: fact + decision persistence on real Postgres,
  fact visibility (every named repository), the route-set assertion (every
  `/api/review*` route is a safe method or a decision-enqueue writing only
  `sync_request`) — `tests/integration/test_code_graph_store.py`,
  `tests/integration/test_admin_review.py`

### Implementation

- [x] T029 [P] [US3] Domain: `FactDraft` vocabulary check against the
  console-managed kinds, `Decision` validation —
  `src/kb/domain/code_graph.py` (FR-FCT-05)
- [x] T030 [US3] Store: fact + decision tables in the Postgres adapter
  (upsert by `fact_key`; decisions keyed `(item_kind, item_key)`; eager
  clear on changed paths) — `postgres_code_graph.py` (FR-FCT-03…04,
  FR-COR-01, FR-COR-04)
- [x] T031 [US3] Inference use case at sync time: contract artifacts first
  (explicit grade), then the model pass over the code graph (doubt flags
  ride the pipeline) — `src/kb/application/use_cases/infer_facts.py`
  (FR-FCT-01…02; model at sync only)
- [x] T032 [US3] Queue + scheduler: `RequestKind` for review decisions;
  the scheduler carries accept/reject/correct out; correct's one-shot
  re-extraction round; payload instructions blanked at finish (FR-COR-02…03)
- [x] T033 [US3] Admin routes per contracts/admin-review.md —
  `src/kb/adapters/inbound/admin/` (GET list + decision-enqueue; session
  rules from capability 006)
- [x] T034 [US3] Frontend review queue: pending facts, evidence, the three
  actions; `npm test`, `npm run typecheck`, `npm run build` green —
  `frontend/src/features/review/`
- [x] T035 [US3] Flip to `done`: FR-FCT-01…05, FR-COR-01…05

**Checkpoint**: facts are stored, judged and corrected through the queue;
the console still never writes generated data.

---

## Phase 5: User Story 4 — Ask the cross-repo questions (Priority: P2)

**Goal**: the flow and event-trace answers, and the impact answer's
conditions surfacing. Covers FR-ANS-03, FR-ANS-02 → `done` (SC-007 full).

### Tests first

- [x] T036 [P] [US4] Trace tests: an event raised in one team's service,
  consumed via a topic by another team's backend, produced onward — the
  trace returns the ordered path with evidence per hop, teams attached;
  nothing computed by a model at question time (no summarizer/extractor
  call observed); a chain stopping at a visibility boundary reads as ended,
  the invisible remainder never appears —
  `tests/application/test_trace.py`
- [x] T037 [US4] Impact-with-conditions test: stored conditions and edge
  cases surface along the walk (closes FR-ANS-02's last obligation) —
  extends `tests/application/test_impact.py`

### Implementation

- [x] T038 [US4] Trace use case + MCP tool `kb_trace` per
  contracts/mcp-tools.md — `src/kb/application/use_cases/`,
  `src/kb/adapters/inbound/mcp_server.py` (FR-ANS-03)
- [x] T039 [US4] Flip: FR-ANS-03 to `done`; FR-ANS-02 `partial` → `done`

**Checkpoint**: all three acceptance questions answerable from stored data.

---

## Phase 6: Polish & Cross-Cutting

- [x] T040 [P] CLI verb `kb code rebuild` — one JSON document (front-door
  X); the ops path after a migration or extraction change —
  `src/kb/adapters/inbound/cli.py`
- [x] T041 [P] Glossary: code map, code graph, fact, decision, system
  entry — `specs/glossary.md`
- [x] T042 [P] Docs: operator guide (turning on `extract_code`, the review
  queue, fixing facts at the source), configuration reference (the flag in
  `sources.yaml`), README layout — `docs/`, `README.md`
- [ ] T043 Deploy: pin the extractor tool in the server image —
  `Dockerfile` (server target), `compose.yaml` untouched (no new env vars —
  the five-places rule does not apply)
- [ ] T044 QA gate (requested): run the qa-do recipe — target, revision,
  commands, outcomes, gaps; distinguish authored/executed/skipped/blocked —
  full gates: `uv run pytest`, DB suite with `TEST_DATABASE_URL`, frontend
  gates, personal-data grep (AGENTS.md)

---

## Dependencies & Execution Order

- **Phase 1** blocks everything — schema, ports, models, fakes.
- **US1** depends on Phase 1 only. **US2** depends on US1 (the graph must
  exist to walk). **US3** depends on US1 (facts ride indexed repositories)
  and shares phase 1's domain file with US2. **US4** depends on US2 and
  US3 (traces run over facts and edges).
- Within a story: tests fail first, then domain, then use case, then
  adapter, then door, then the status flips — the flip and the `# Covers:`
  claims land in the same change as the implementation (constitution).
- `tests/test_spec_coverage.py` is the referee: a `done` row without a test
  claim, or a claim for an id no spec defines, fails the build.

## Parallel Opportunities

- T002/T003/T004/T005 (models and ports) after T001's shape is fixed.
- T009/T010 (test files) together; T018/T019 together; T026/T027 together.
- T012/T013 (gateway, extractor adapters) touch different files.
- Frontend (T034) and backend routes (T033) share only the contract.

## Implementation Strategy

**MVP first**: Phase 1 → US1 → US2 → stop and validate — the deterministic
slice answers the structural impact question with no model, no review loop
and no new credential. Then US3 → US4, each story independently shippable
and committed as one atomic change.

## Notes

- No new environment variables are expected: the flag lives in
  `sources.yaml`, the extractor command is fixed in the adapter, the model
  endpoint is the summarizer's.
- No new source kind: `extract_code` is one field on the GitLab config
  (plan P-10); FR-SRC-06's rule holds a fortiori.
- The end-to-end run is not extended for this capability: it would need a
  live GitLab and the extractor tool in CI; the integration suite covers
  the store, and the recovery pass is proven against fixture trees.
- Commit after each story, on the requester's approval; never commit
  without the personal-data grep.