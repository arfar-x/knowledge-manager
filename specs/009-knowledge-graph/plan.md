# Implementation Plan: Knowledge Graph

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md) | **Research**: [research.md](research.md)

**Input**: Feature specification from `specs/009-knowledge-graph/spec.md`

## Summary

The knowledge graph answers "what is X?" as one entity and — in its second
slice — "what relates to X?" from typed edges. Entries remain the source of
truth; the graph is a derived, rebuildable layer behind a `GraphStore` port,
the shape `entry_search` already has. Slice 1 is the deterministic layer:
chunk nodes with adjacency edges, and entity/topic hubs — resolve across
existing entries, group the matches into facets, serve through a read-only
MCP tool. Slice 2 adds the model: typed relations extracted at sync time.
No model on the query path; visibility decided by the strictest endpoint;
storage decided by research, not fashion. Operators get an overview-first
console view that reads the graph and never writes it — the sources are the
source of truth (D-9).

## Technical Context

**Language/Version**: Python 3.12+.

**Primary Dependencies**: pydantic for the boundary models (allowed inside
every layer). Slice 1 adds no third-party dependency; slice 2's extraction
call reuses the summarizer's OpenAI-compatible client, with `instructor`
under evaluation (D-5).

**Storage**: the existing Postgres. Slice 1 adds derived tables for chunks
and adjacency edges under capability 007's schema and migration rules
(append-only, new numbered file); slice 2 adds the typed-edge table and the
version-keyed extraction cache (D-8). The hub itself is computed from
`entry`/`entry_search` and stores nothing; the chunk layer holds excerpts
and the cache holds model output — both derived and rebuildable.

**Testing**: pytest; use cases proven against the in-memory fakes in
`tests/application/fakes.py`; the graph store proven in `tests/integration/`
with `TEST_DATABASE_URL`; the console's read-only view proven by admin API
tests and frontend tests (`npm test`); `tests/test_spec_coverage.py`
enforces the planned→done flow on every FR-GRP/FR-CHK/FR-REL/FR-GRV/
NFR-GRP id.

**Target Platform**: Linux server; the hub runs inside the MCP server, the
scheduler and the CLI processes.

**Project Type**: library at the core, consumed by the existing service
processes (capability 008).

**Performance Goals**: the hub waits on nothing but the catalog database
(NFR-GRP-01); extraction scales with changed documents (NFR-GRP-02).

**Constraints**: no model on the query path (VI); fail-closed visibility
(VIII); one write funnel (IV); nothing a model can call writes (IX); the
default image stays free of the console's extras.

**Scale/Scope**: 10³–10⁴ nodes and edges (NFR-GRP-04); 1–2 hop questions.

## Constitution Check

- **I. Dependencies point inward only**: the graph store is a port in
  `application/ports/`, implemented in `adapters/outbound/`, constructed in
  the composition root; resolution rules are pure `domain/`. Holds — the
  boundary test enforces it.
- **III. Validate at every boundary**: extracted triples are validated
  against the vocabulary where they cross; edges are frozen pydantic models
  with `extra="forbid"`; an invalid edge is impossible to construct; chunk
  rows are bounded and require their owning entry.
- **IV. One funnel for writes**: extraction runs inside
  `reconcile_document`; edges are written nowhere else.
- **V. The console never writes the catalog**: the console's graph surface
  is read-only end to end — every graph route is a safe method, the admin
  role gains no write grant on any graph table, and a test proves the route
  set contains no write route (FR-GRV-04, D-9). Holds — trivially, since
  nothing writes at all.
- **VI. No model on the query path**: the hub is assembled from stored
  data; the model is consulted at sync only.
- **VIII. Fail closed**: invisible entries and edges are not-found, never
  flagged or partial — the same answer a missing entry gives.
- **IX. Nothing a model can call writes**: the new MCP tools are read-only,
  and so is the console's graph surface — no door writes graph data except
  the sync funnel.
- **XII. Migrations are append-only**: slice 2's tables are a new numbered
  migration file.
- **XIV. Record failures; do not raise them at loop boundaries**: a failed
  extraction is recorded and reported, never raised at the run boundary.

No violations; Complexity Tracking is empty.

## Decisions and why

**D-1 — Phasing: entity hub first (option 1), typed relations second.**
Slice 1 resolves and serves entities from what the catalog already holds —
no new storage, no model, no migration. Slice 2 adds extraction and the
edge store.
*Why*: (a) the anchor question ships before the risky part — extraction
quality is unknown until it runs on real sources; (b) slice 1 needs no
graph store, so the storage decision is off the critical path; (c) the hub
is not throwaway — option 2 serves the same question from the graph, so
slice 1's use case and door survive the switch; (d) the first increment is
one use case plus one tool, which is what "don't complicate" allows.
*Option 2 (graph first) — recorded; adopted as the destination, not as the
slice order*: build extraction and
storage first, serve both question classes from the graph. Pick it if
relation questions are judged more important than the anchor question, or
if name/alias resolution is judged too weak to be useful on its own.
*Asymmetry*: starting with option 1 and switching later reuses slice 1;
starting with option 2 and reverting throws the store away. The cheap
reversal decides it. **Decided (2026-12-17): sequential — both slices,
slice 1 first.** The requester: "do both sequentially as they are
incremental steps to option 2". The destination is option 2's end state —
the full graph — and option 1's phasing is the path to it: slice 1 ships
the deterministic layer, slice 2 adds the model.
*Update (2026-12-17, after the chunk decision, D-7)*: chunking and
adjacency are deterministic — no model — so slice 1 now ships a working,
model-free retrieval layer (chunks + hubs + structural neighbors), and the
model arrives only in slice 2. The asymmetry is unchanged; the
recommendation stands.

**D-2 — Storage: plain Postgres tables behind `GraphStore`. Not AGE, not
Neo4j, yet.**
*Why*: research.md Q1/Q2. At 10³–10⁴ edges and 1–2 hops, two tables plus a
recursive CTE cover every question on the table; visibility is a WHERE on a
column — fail-closed by construction, the pattern `entry_search` already
uses; rebuild is delete-and-reinsert inside the funnel; zero operational
change.
*Why not AGE*: it would change the database image (official
`postgres:15-trixie` → `apache/age` or a self-built extension image), add
per-connection `LOAD` and transaction semantics its own README warns about
(the psycopg v3 savepoint trap), put `CREATE EXTENSION` order inside the
`kb init` contract (NFR-DEP-10), and make queries stringly-typed Cypher in
SQL — for multi-hop power the feature does not use yet. Full comparison in
research.md Q2. The requester noted (2026-12-17) that the service is not
launched yet, so the image swap and upgrade coupling are cheap now and
later; the verdict rests on the permanent costs — transaction semantics,
grants order, stringly-typed queries — and on wins the feature does not use
yet, not on switch timing. The requester accepted plain tables on this
verdict (2026-12-17); it stands.
*Why not Neo4j now*: a JVM service plus backup and upgrade discipline for a
scale that does not need it. It remains the documented upgrade path.
*Revisit triggers*: research.md — ~10⁵ edges, 3+ hop questions,
graph+vector hybrids, or an org-wide Cypher skill.
*Reversibility*: the port (NFR-GRP-03) makes any later swap an adapter, not
a rewrite.

**D-3 — Entity identity: normalized name plus an explicit alias list.**
Resolution goes through `domain/text.normalize` (FR-GRP-03) over entry
names, aliases and keywords. *Why*: it is the seed the entry model already
carries; it is deterministic and testable; it needs no embeddings service.
Borrowed from LlamaIndex's name-as-node and improved — their identity has
no alias resolution at all (research.md Q3). Known limit: same-name
collisions merge (gap KG-01); the fix is in the sources — distinct names or
explicit alias lists — not in the graph layer.

**D-4 — Extraction: schema-guided, controlled vocabulary, provenance,
log-and-continue.**
The extractor emits only `(subject, relation, object)` triples whose
relation kind and entity types come from a fixed vocabulary (FR-REL-02);
out-of-vocabulary triples are rejected and counted. Every edge keeps
provenance to its source entry (FR-REL-03). A failing document is skipped
and reported, never fatal (FR-REL-05). *Why*: this is LlamaIndex's
`SchemaLLMPathExtractor` pattern minus the framework — strict vocabularies
and per-triple validation match the repository's fail-closed philosophy,
and provenance is what makes the graph rebuildable and citable
(research.md Q3). Query-time lookup stays template-parameterized; no free
LLM-generated graph queries, ever.

**D-5 — `instructor`: evaluate at the start of slice 2; do not adopt now.**
The parked instruction stands: evaluate as part of the graph work, do not
implement yet. Research found nothing in LlamaIndex's approach that needs a
capability instructor lacks; the concrete replacement candidate is the
hand-written JSON extraction/retry in `llm_summarizer.py`. The evaluation
decides the extraction plumbing (D-4), not whether the graph exists.

**D-5 verdict (slice 2, before T020): keep the hand-written retry; do not
adopt `instructor`.** Evaluated against `llm_summarizer.py`'s existing
pattern — `response_format={"type": "json_object"}` where the endpoint
honors it, fence-stripping plus brace-boundary recovery for malformed JSON,
one same-request retry with a reminder, then log-and-continue — and against
what the extraction contract actually needs:

- The real gate is not "is it JSON", it is "is every triple inside the
  vocabulary and does each endpoint resolve" (FR-REL-02, FR-REL-07). That
  validation is per-triple pydantic + `Vocabulary.allows` + catalog
  resolution, and it lives in the use case, not the HTTP client. An
  instructor schema would validate the same things a second time, or none
  of them and leave the same gap.
- The failure policy is already the spec's: one bad document is skipped and
  reported, never fatal (FR-REL-05). `ExtractRelations` catches every
  extractor exception and counts rejects; instructor's retry loop adds
  latency and a dependency without changing that outcome.
- Endpoints vary: some honor `response_format`, some do not, and the
  hand-written path degrades to plain completion. Instructor's structured
  outputs assume endpoint features this catalog cannot promise.
- Cost: a new third-party dependency in the sync path (pyproject + lock),
  against a pattern one adapter already runs in production shape.

Revisit only if the extraction contract grows past a flat triple list, or a
deployment needs instructor-style typed retries across many calls.

**D-6 — Doors: a third read-only MCP tool; the console via D-9.**
Slice 1 adds `kb_entity` beside `kb_search`/`kb_get`; slice 2's relation
questions get their own read-only tool. *Why*: "nothing a model can call
writes" (IX) — every door toward the graph is read-only; the only writer is
the sync funnel; "both users
and agents" ask through the AI client, so the MCP door serves both. The
"exactly two tools" row (FR-MCP-01) is amended in the same change that adds
the third — the spec, not the code, records the exception. The
related-retrieval door (story 3) may become a second read-only tool beside
`kb_entity`; its final shape is fixed at tasks time.
*Flow (decided 2026-12-17)*: retrieve-then-decide — the graph door may be
the caller's first call with no search first; results carry each node's
catalog path and the agent decides follow-ups. The flow is only fragile if
the graph grows its own visibility copy or its own hint format; both are
already forbidden — visibility flows through the catalog record (FR-CHK-06),
hints use search's contract (FR-GRP-02), and invisible or missing reads as
the same not-found (FR-GRP-05). Stale graph data degrades safely: a gone
entry reads not-found on follow-up, a changed one returns fresher catalog
truth than the excerpt.

**D-7 — Chunk nodes: excerpt text in the derived layer, located by the
catalog.**
The requester chose chunks as graph nodes (2026-12-17): "returned related
data is not that long as summaries" — chunks are the compact context unit;
nodes relate to each other, and every node relates to a catalog record that
holds the path, the summary and the catalog info. Design: chunk text lives
in the graph layer only, never in the entry (the entry model is unchanged);
each chunk carries its position number in the full document (FR-CHK-05) and
links to its owning entry and to adjacent chunks (deterministic, at sync
time); typed and mention edges from the model pass attach in slice 2;
retrieval returns excerpts, not documents, each with the catalog record's
fetch hint. *Why no embeddings*: retrieval stays structural — edges, not
similarity — so constraint C1 (no embeddings service) holds (NFR-GRP-05);
the positioned chunk layer is nonetheless the substrate a later
semantic-search capability would embed over — the payoff of building chunks
now. *RBAC*: graph resources inherit capability 005's model — a source's
`groups`/`roles` in `source_visibility` — so a chunk is visible exactly
when its owning entry is (FR-CHK-06); no new authorization concept. *Why
the retention note stands*: chunk text is verbatim document text in a
derived table; `store_raw_content` does not gate it, though the catalog
already keeps whole bodies in `entry_content` for opted-in sources (gap
KG-03). Borrows LlamaIndex's chunk-node and PREVIOUS/NEXT pattern
(research.md Q3) minus the framework.

**D-8 — Reliability: version-keyed extraction cache, bounded writes and
reads.** A premortem on the draft spec (2026-12-17) found FR-REL-04's
"exactly" untrue for model-derived edges: a rebuild that re-runs the model
drifts, and costs a call per document. Fix, with house precedent —
`entry_content` stores text keyed by `(entry_id, source_version)`:
extraction results are stored keyed by document version, plus the
vocabulary and prompt version, so a vocabulary change cannot keep
old-kind edges alive. Consequences, each a requirement row:
- Rebuild reuses stored results for unchanged documents and re-extracts
  only changed ones; re-syncing an unchanged document is free and cannot
  duplicate edges (FR-REL-08). "Exactly" now means: deterministic layers
  byte-exact, model edges exact per unchanged version (FR-REL-04).
- Extraction resolves endpoints against the catalog through the hub's
  normalization; unresolved triples are rejected and counted — no ghost
  endpoints, the classic graph bug (FR-REL-07).
- Entry deletion or change replaces or deletes its derived graph data in
  the same funnel step; no dangling edge is ever served, not even between
  syncs (FR-REL-09).
- Rebuild runs in one transaction, so readers see the old graph or the new
  one, never half — the `rebuild_search_index` pattern (FR-REL-04).
- Queries are capped at 2 hops and a result limit: KG-02's ceiling is a
  designed bound, not just a gap (NFR-GRP-06).

*Ops note*: chunking parameters and the vocabulary are configuration; a
change to either invalidates the derived layer and requires the full
rebuild. *Prompt injection*: bounded by design — vocabulary plus endpoint
resolution limit fabricated edges to real entries and allowed kinds, and
provenance attributes every edge to its source entry. *Backups*: the graph
layer needs none; it is derived, and rebuild is the restore path.

**D-9 — Console: overview-first, read-only graph view. Curation rejected.**
The requester asked for console CRUD with an optimized view (2026-12-17):
"only top nodes are shown, selecting each shows their detailed relations…
I don't want to show the entire graph which might be heavy." The view
design stands; the write abilities were dropped in a second refinement the
same day: "the data-sources are the source of truth, so any change that
must survive after syncing done by the operator is not the mission of this
project and must only be done in the actual document contents in their
platforms like confluence or jira or gitlab. so drop admin abilities to
create/update the graph, it should only be able to view/read the graph."

- *View*: overview first, details on demand. Top ~50 nodes ranked by
  connectivity and capped, rendered as accessible HTML — not a canvas.
  Selecting a node opens its detail: catalog record, bounded one-hop
  expansion, chunks with their positions. The API exposes no full-graph
  route, so the heavy case cannot happen by accident (FR-GRV-01); a test
  asserts the route set (SC-007). Rejected: a force-directed full-graph
  canvas — a hairball at 10³–10⁴ nodes, slow, and inaccessible to keyboard
  and screen readers. `shortcut: plain SVG/CSS for the ego view; adopt
  cytoscape.js if the detail panel outgrows it — not before.`
- *Read-only*: the graph is derived and the sources are the source of
  truth, so an operator write would either die at the next rebuild or
  become a second, competing store of graph facts. Both were rejected:
  hand-edits to derived data, and a curation overlay merged on read (the
  earlier design, dropped 2026-12-17). A correction is made in the source
  document and arrives at the next sync — one truth, one path. Every graph
  route is a safe method; a test proves no write route exists (FR-GRV-04).
- *Scope*: the console sees every source (FR-VIS-12); the RBAC filtering
  of FR-CHK-06 and FR-REL-06 governs the model-facing doors, not the
  console (FR-GRV-03).

## Project Structure

### Documentation (this feature)

```text
specs/009-knowledge-graph/
├── spec.md          # requirements (accepted)
├── research.md      # Phase 0 output — storage and extraction research
├── plan.md          # this file
├── data-model.md    # tables, hub shape, the graph picture, ports
├── contracts/       # mcp-tools.md, admin-routes.md
└── tasks.md         # dependency-ordered task list
```

### Source Code (repository root)

```text
src/kb/
├── domain/                  # entity resolution + chunk/edge models
├── application/
│   ├── ports/               # graph_store.py — slices 1–2 (NFR-GRP-03)
│   └── use_cases/           # chunking + entity_hub.py — slice 1;
│                            # extraction — slice 2
└── adapters/
    ├── inbound/             # mcp_server.py: kb_entity (slice 1); cli;
    │                        # admin: read-only graph routes (D-9)
    └── outbound/            # postgres graph store;
                             # sql/migrations/003_*.sql — append-only
frontend/                    # graph view: top nodes + detail panel (D-9)
tests/
├── application/             # fakes extended; hub use-case tests
├── domain/                  # resolution tests (normalize, alias matching)
└── integration/             # rebuild + visibility + read-only route set
```

**Structure Decision**: the existing layered layout, unchanged — a new
capability adds files to it, never directories beside it. Names above are
provisional; the tasks step fixes them.

## Complexity Tracking

No violations to track.