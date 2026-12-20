# Feature Specification: Knowledge Graph

**Created**: 2026-12-17

**Status**: Accepted

**Input**: User description: "What is Project X?" — one entity described in
facets by many teams: engineering calls it a gateway microservice, sales
calls it the main product, product lists its features, design links the
Figma files. The catalog should hold that knowledge like a brain for the
organization, so both people and agents can ask about a thing and get back
what every team knows. Graph storage is to be investigated before adoption
(research.md); ideas may be borrowed from LlamaIndex's graph strategies; the
system must not be complicated.

Later refinement (2026-12-17): graph nodes include document chunks; related
data returns as short excerpts, not long summaries; every node links to a
catalog record that holds the path, the summary and the catalog info.
Chunks carry their position number in the full document, and graph access
inherits the catalog's visibility model as its RBAC (FR-CHK-05, FR-CHK-06).
The console gained a graph view the same day: an optimized top-nodes-first
view, read-only (story 4, D-9).

Later refinement (2026-12-17, second pass): the data sources are the source
of truth, so anything that must survive a sync is fixed in the source
documents (Confluence, Jira, GitLab), never in the graph layer. The
console's graph write abilities were dropped with this principle: the
console views and reads the graph and never modifies it; there is no
curation overlay and no second store of graph facts.

The knowledge graph is a derived layer over the catalog: entries stay the
source of truth, and everything the graph serves is rebuildable from them.
It holds four kinds of node — documents, entities, topics and chunks — each
linked to the catalog record that locates it. Chunking, the hubs and the
adjacency edges are deterministic; typed relations come from a model at sync
time (plan.md, decisions D-1, D-2 and D-7).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Answer "What is Project X?" as one entity (Priority: P1)

A person or an agent asks about one thing — a project, a system, a product,
a term. The catalog resolves it against entry names, aliases and keywords
and returns one entity hub: the resolved name and its aliases, the facets of
entries describing it grouped by source and owning team — engineering's
"gateway microservice", sales' "main product", product's features, design's
Figma links — and for every facet the exact call that reads the real
document. The hub is assembled from what sync already recorded; no model is
consulted at question time.

**Why this priority**: This is the anchor question the feature exists for,
and the only slice that delivers it without new infrastructure: no graph
store, no extraction, no model on the path. Value ships before the risky
parts, and the hub survives either phasing decision — option 2 builds on it
too (plan.md D-1).

**Independent Test**: Seed the in-memory fakes with entries describing one
entity from several sources; call the entity use case; assert aliases, facet
grouping, fetch hints and visibility filtering. No database, no model, no
network.

**Acceptance Scenarios**:

1. **Given** entries from engineering, sales, product and design describing
   "Project X", **when** an agent asks what Project X is, **then** it gets
   one hub with four facets, each naming its source and ending in the call
   that reads the real document (FR-GRP-01, FR-GRP-02).
2. **Given** an entry whose source the caller cannot see, **when** the
   caller asks about the entity, **then** that facet does not appear;
   **given** no visible entry describes the entity, **then** the answer is
   not-found, indistinguishable from a nonexistent entity (FR-GRP-05).
3. **Given** the model endpoint is down, **when** the hub is served,
   **then** it is served unchanged (FR-GRP-04).

---

### User Story 2 - Typed relations extracted at sync time (Priority: P2)

During reconciliation, documents yield typed relations — `depends_on`,
`owned_by`, `has_design` — from a fixed, small vocabulary. Every edge keeps
provenance: the entry it came from. The graph is derived: a full rebuild
deletes and recomputes it from entries, and a document that changes or
disappears takes its edges with it. Extraction is the summarizer's shape of
work: at sync only, failure on one document is skipped and reported, never
fatal.

**Why this priority**: Relations are what make "what depends on X" and "who
owns X" answerable, but extraction quality is unknown until it runs on real
sources, and it costs model calls. Slice 1 proves the read path and the
question shape first; this slice adds the write path behind the same funnel.

**Independent Test**: Run extraction against a fake summarizer over seeded
documents; assert in-vocabulary triples are stored with provenance,
out-of-vocabulary triples are rejected and counted, and a failing document
ends the run reported, not aborted.

**Acceptance Scenarios**:

1. **Given** a document stating a relation in the vocabulary, **when** it is
   reconciled, **then** an edge exists with its provenance entry (FR-REL-01,
   FR-REL-03).
2. **Given** a model output naming a relation outside the vocabulary,
   **when** it is validated, **then** the triple is rejected and counted,
   never stored (FR-REL-02).
3. **Given** the model endpoint errors on one document, **when** the run
   continues, **then** the document's extraction is skipped and reported and
   the run finishes (FR-REL-05).

---

### User Story 3 - Retrieve related context through a read-only door (Priority: P3)

An agent asks "what depends on Project X?", "who owns the payments
gateway?", or asks for related context around a thing it is working on. A
read-only front door answers from the graph: related entities, topics and
chunks. Chunks come back as short excerpts — compact context, not long
summaries — and every returned node is linked to its catalog record, which
supplies the path and summary and ends in the fetch hint. Only edges whose
both endpoints the caller can see are returned. Nothing a model can call
writes.

**Why this priority**: The question class the graph exists for, but it
needs slice 2's edges to exist first.

**Independent Test**: Against the in-memory graph fake, ask relation
questions under different callers; assert results, both-endpoint filtering,
and that no write path exists through the door.

**Acceptance Scenarios**:

1. **Given** edges extracted in slice 2, **when** an agent asks what depends
   on an entity, **then** it gets the visible edges, each with its
   provenance (FR-REL-06).
2. **Given** an edge whose target entry is invisible to the caller, **when**
   the caller traverses from a visible source, **then** the edge is not
   returned (FR-REL-06, FR-GRP-05).
3. **Given** a chunk adjacent to the requested thing, **when** the agent
   asks for related context, **then** it gets the chunk's excerpt text with
   its catalog record's fetch hint — not the whole document (FR-CHK-03).

---

### User Story 4 - Operate the graph from the console (Priority: P2)

An operator opens the console's graph view. It shows top nodes only — the
most connected things in the catalog — as a ranked, capped, accessible list;
never the full graph. Selecting a node opens its detail: the catalog record
(path, summary, catalog info), its relations as a bounded one-hop
expansion, and its chunks with their positions. The console reads and views
the graph; it never modifies it — the data sources are the source of truth,
so a correction is made in the source document and arrives at the next sync.

**Why this priority**: operators need eyes on the graph before extraction
quality is trusted; wrong edges are fixed in the sources, not here. The view
builds on story 1's data; typed relations need story 2's edges.

**Independent Test**: admin API tests against the test database asserting
every graph route is read-only; frontend tests for the top view and detail
panel.

**Acceptance Scenarios**:

1. **Given** a graph with many nodes, **when** an operator opens the graph
   view, **then** they see ranked top nodes only, and no API route returns
   the entire graph (FR-GRV-01, FR-GRV-02).
2. **Given** a source document corrected at its platform, **when** the next
   sync runs, **then** the graph reflects the correction through the normal
   rebuild — no console edit was involved (FR-GRV-04).
3. **Given** the console's graph surface, **when** tests inspect the route
   set, **then** every route is a safe method and no route writes graph or
   catalog data (FR-GRV-04).

---

### Edge Cases

- Two distinct things share a name: resolution merges them into one hub —
  the known gap KG-01. The fix is in the sources: distinct names or an
  explicit alias list in the documents.
- An entity's document is deleted at the source: the entry goes missing, the
  hub shrinks at the next rebuild; a dead fetch hint is never served.
- A question matches nothing: not-found, the same answer search gives; the
  gap log stays search's.
- An alias collides across entries (one entry's alias is another's name):
  the hub lists every matching entry; grouping keeps the collision visible.
- Extraction returns an empty or malformed payload: treated as a failed
  extraction — skipped, reported, never stored.
- A document yields no usable text at sync time: it gets no chunks; the run
  reports the count, not an error.

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered. Statuses:
`done` (implemented, test-claimed), `partial`, `planned`, `deferred`.

### Entity hub — `FR-GRP`

| id | Requirement | Status |
|---|---|---|
| FR-GRP-01 | The catalog MUST resolve a question about one thing — a project, system, product, topic or term — against entry names, aliases and keywords, and MUST return one entity hub: the resolved name, its aliases, and facets of the entries describing it, grouped by source and owning team. | done |
| FR-GRP-02 | Every facet MUST carry a fetch hint — the exact call that reads the real document — under the same contract search results use. | done |
| FR-GRP-03 | Name and alias matching MUST normalize both sides through the same normalization search uses, so ZWNJ folding and case behave identically in both doors. | done |
| FR-GRP-04 | The hub MUST be assembled from stored catalog data alone: no model call and no network fetch at question time. | done |
| FR-GRP-05 | The hub MUST contain only entries the caller can see; facets from invisible sources MUST NOT appear; an entity with no visible entry MUST read as not-found, indistinguishable from a nonexistent entity. | done |
| FR-GRP-06 | The hub MUST report what it aggregated — entry and source counts per facet — so a caller can weigh a thin facet. | done |
| FR-GRP-07 | The hub MUST be an orientation call, not a catalogue listing: each facet MUST carry at most a bounded sample of its entries by default (five, or the caller's `limit`), MUST report the facet's true match count, and the hub MUST flag when any facet was sampled — a hub for a common name must not cost thousands of tokens. The optional `limit` argument raises the sample, capped by the candidate pool. | done |

### Chunks — `FR-CHK`

| id | Requirement | Status |
|---|---|---|
| FR-CHK-01 | The graph MUST hold chunk nodes — short excerpts of synced documents — in the derived layer only, never in the entry, each linked to the catalog record it came from, which supplies the path, the summary and the catalog info. | done |
| FR-CHK-02 | A chunk MUST be rebuilt from its source document: a changed document rebuilds its chunks, and a missing document's chunks are dropped — the derivability rule (FR-REL-04) applied to chunks. | done |
| FR-CHK-03 | Retrieval MUST return related nodes as compact context — a chunk's excerpt, an entity's or topic's name and aliases — with each node's catalog record and its fetch hint, never whole documents. | done |
| FR-CHK-04 | Consecutive chunks of one document MUST be linked by adjacency edges built deterministically at sync time, with no model call. | done |
| FR-CHK-05 | Every chunk MUST carry its position number — its order in the full source document — so ordering, adjacency and rebuild are deterministic and a caller can navigate within the document. | done |
| FR-CHK-06 | Graph resources MUST obey capability 005's visibility model (FR-VIS-01, FR-VIS-06) as their RBAC model: a chunk is visible exactly when its owning entry's source is visible to the caller, and retrieval returns only chunks whose catalog record passes that test. No new authorization concept is introduced — the sources' `groups` and `roles`, inherited. | done |

### Relations — `FR-REL`

| id | Requirement | Status |
|---|---|---|
| FR-REL-01 | Typed relations MUST be extracted only while a document is reconciled — inside the single write funnel — never on the query path. | done |
| FR-REL-02 | Relation kinds and entity types MUST come from a fixed vocabulary configured with the sources; a triple outside the vocabulary MUST be rejected and counted, never stored. | done |
| FR-REL-03 | Every stored edge MUST carry provenance: the entry — or, for a chunk-derived edge, the chunk — it was extracted from, so it can be attributed, traced back to the text that produced it, and rebuilt. | done |
| FR-REL-04 | The relation layer MUST be fully derivable: deleting the edges and recomputing them from entries and the stored extraction results MUST restore them with no manual repair step, in a single transaction so a reader sees the old graph or the new one, never a partial one. The deterministic layers MUST come back byte-exact; model-derived edges MUST come back exact per unchanged document version. The chunk layer is rebuilt from the source document by the sync funnel (FR-CHK-02), not by a rebuild: a rebuild has no source access, so it leaves existing chunks alone. | done |
| FR-REL-05 | An extraction failure on one document MUST be skipped and reported, never fatal to the run — the bad-document rule applied to the model. | done |
| FR-REL-06 | Relation questions MUST be answerable through a read-only front door returning structured results, and an edge MUST be returned only when the caller can see both endpoints. | done |
| FR-REL-07 | Extraction MUST resolve each triple's endpoints against the catalog through the same normalization the entity hub uses; a triple whose endpoints do not resolve MUST be rejected and counted, never stored — the graph holds no edge pointing at nothing. | done |
| FR-REL-08 | Extraction results MUST be stored keyed by the document version that produced them — the `entry_content` pattern — so a rebuild re-extracts only changed documents, and re-syncing an unchanged document neither costs a model call nor duplicates edges. The one exception is FR-REL-11: a document the configured vocabulary has never seen is extracted once, without re-summarising. | done |
| FR-REL-09 | When an entry is deleted or changed, the graph data derived from it — chunks, adjacency and edges — MUST be replaced or deleted in the same funnel step; an edge whose provenance entry no longer exists MUST NOT be served, not even between syncs. | done |
| FR-REL-10 | Extraction MUST offer the model a bounded candidate set of known entries — the most connected nodes plus entries similar to the document's title — and MUST accept a catalog entry id the model returns beside an endpoint name; an id is honoured only when it is in the candidate set and the entry exists, while name-only resolution stays strict (FR-REL-07). The candidate set never includes the document's own entry. | done |
| FR-REL-11 | When a source's relation vocabulary is configured or changed after its documents were catalogued, the next sync MUST extract relations for those unchanged documents — extraction only, never re-summarising — so enabling or changing a vocabulary takes effect on the existing catalog without a force run. A document whose extraction cache already holds a row for the current vocabulary version MUST NOT be re-extracted or have its edges rewritten. | done |
| FR-REL-12 | The provenance text served beside a claim MUST be a bounded excerpt, not the whole chunk it was read from: cut at a word boundary to at most 140 characters, marked so the cut is visible. The stored chunk keeps its full text — the cut happens at the door, not in the graph, so the claim's source can still be walked to afterwards. | done |
| FR-REL-13 | `kb_related` MUST serve its neighbours page by page: an optional `offset` argument (a negative one reads from the start), and a `next_offset` in the answer that is null on the last page, so a model can walk past the per-call cap without reading more than one page at a time. Pages follow the store's one deterministic order, so walking `next_offset` reproduces the full list with no gaps or duplicates. The visibility rule still applies per page (FR-REL-06), and the read stays bounded (NFR-GRP-06). | done |

### Console graph view — `FR-GRV`

| id | Requirement | Status |
|---|---|---|
| FR-GRV-01 | The console's graph view MUST show top nodes only — ranked by connectivity and capped — and the API MUST NOT offer a route that returns the entire graph; a node's detail MUST be shown on selection. | done |
| FR-GRV-02 | Selecting a node MUST show its detail: its catalog record (path, summary, catalog info), its relations as a bounded one-hop expansion -- one drawn node per document, parallel claims to the same neighbour merged into one labelled edge -- and its chunks with their positions. | done |
| FR-GRV-03 | The console's graph view MUST follow the console's operator scope (FR-VIS-12): operators see every source; the RBAC filtering of FR-CHK-06 and FR-REL-06 governs the model-facing doors, not the console. | done |
| FR-GRV-04 | The console's graph surface MUST be read-only: every graph route MUST be a safe method, no graph table MUST be writable through the console, and a test MUST prove the route set contains no write route. Corrections are made in the source documents and arrive at the next sync. | done |
| FR-GRV-05 | The console's node list MUST be searchable: the overview route MUST accept an optional query term matching any language of an entry's title, case-insensitively, as an exact match or a partial (substring / phrase) match -- an exact title match MUST rank before a partial one, and the result MUST stay ranked by connectivity and capped (FR-GRV-01, NFR-GRP-06). | done |

### Non-functional — `NFR-GRP`

| id | Requirement | Status |
|---|---|---|
| NFR-GRP-01 | The entity hub MUST wait on nothing but the catalog database — the guarantee search makes (NFR-PRF-02). | done |
| NFR-GRP-02 | Extraction cost MUST scale with the documents a run reconciled, never with the size of the catalog. | done |
| NFR-GRP-03 | The graph MUST sit behind a port in `application/`, so the store is a replaceable adapter and no use case names a database. | done |
| NFR-GRP-04 | The graph MUST be designed for 10³–10⁴ nodes and edges; a dedicated graph database is out of scope until a revisit trigger in [research.md](research.md) is met. | done |
| NFR-GRP-05 | Graph retrieval MUST be structural — edges, not embeddings: no embeddings service and no vector store is introduced (constraint C1). | done |
| NFR-GRP-06 | Graph queries MUST be bounded: at most 2 hops deep and capped in result count like search results — a dense hub MUST NOT be able to stall the database with unbounded path exploration. | done |

### Key Entities

- **Entity**: one resolved thing — name, alias list, the entries that
  describe it. Computed per question in slice 1; never a second registry of
  "things" beside entries.
- **Facet**: one source-and-team's slice of an entity's entries, with its
  fetch hints. Derived, never stored separately.
- **Chunk**: a short excerpt of one document, kept in the graph layer with
  its position, linked to the owning entry. Derived; rebuildable; never in
  the entry itself.
- **Edge**: a relation between two nodes — entries, entities, topics,
  chunks — with provenance. Derived; rebuildable.
- **Catalog record link**: every node points at the entry that locates it —
  the path, the summary, the catalog info. The graph relates; the catalog
  locates.
- **Vocabulary**: the fixed list of relation kinds and entity types the
  extractor may emit. Configuration, not data.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: An agent answers "what is X" for a seeded entity in one call,
  with facets from at least two sources, each ending in a working fetch hint.
- **SC-002**: Across the visibility matrix of the in-memory fakes, no
  invisible entry or edge is ever returned; an entity with nothing visible
  reads as not-found.
- **SC-003**: A full rebuild reproduces the graph — the integration suite
  deletes the graph, rebuilds, and compares.
- **SC-004**: With the model endpoint down, extraction is reported as failed
  and the hub and search are unaffected.
- **SC-005**: A related-context call returns chunk excerpts measurably
  shorter than the entries' summaries, each with a working fetch hint.
- **SC-006**: The console's graph surface is provably read-only: a test
  asserts every `/api/graph/*` route is a safe method and the admin role
  holds no write grant on any graph table.
- **SC-007**: The console's first graph-view paint issues only the top-node
  request; a test asserts the API exposes no full-graph route.

## Assumptions

- Askers reach the catalog through an AI client (MCP) — "both users and
  agents" ask the same door. The console's graph view is in scope (story 4),
  read-only; other console screens are unchanged.
- Extraction uses the same OpenAI-compatible endpoint as summarization; no
  new credential.
- Entry names, aliases and keywords are the resolution seed; no embeddings
  service is introduced.
- The chunk layer stores excerpts of document bodies the sync pipeline
  already reads; it introduces no new access to sources.
- Graph access reuses capability 005's visibility model — a source's
  `groups` and `roles`, recorded in `source_visibility` — as the RBAC model
  for graph resources (FR-CHK-06); no new identity or permission concept.
- The chunk layer — positioned excerpts, deterministically rebuilt — is also
  the substrate a future semantic-search capability would embed over. That
  capability is out of scope here; NFR-GRP-05 holds for v1.
- The flow is retrieve-then-decide (decided 2026-12-17): an agent MAY call
  the graph door first with no catalog search; graph results carry each
  node's catalog path, and the agent decides whether to follow a path for
  the URL or summary. The doors are independent — a graph miss never blocks
  or requires a search call, and a search is never a prerequisite for the
  graph door.
- The `instructor` evaluation (research.md Q3) is the first step of slice 2;
  it evaluates, it does not yet adopt.

## Known Defects and Gaps

### Gaps

- **KG-01**: Name-based resolution cannot separate two distinct things that
  share a name; they merge into one hub. The fix is in the sources —
  distinct names or an explicit alias list in the documents — and automatic
  disambiguation is not built.
- **KG-02**: One to two hops only. Deeper traversal hits the recursive-CTE
  ceiling; the revisit triggers in research.md name when a graph database
  earns its cost.
- **KG-03**: Chunk text is verbatim document text kept in the derived graph
  layer; the `store_raw_content` opt-in does not gate it, because the sync
  pipeline reads every document's body anyway. The catalog already keeps
  whole raw bodies in `entry_content` for sources marked `store_raw_content`
  (glossary: "Stored text"), so verbatim text in the database is not new for
  opted-in sources; chunks extend it to every synced source. Revisit if an
  operator expects no ungated verbatim copies.