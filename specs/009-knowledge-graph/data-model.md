# Data Model: Knowledge Graph

The derived graph layer: what it stores and what it computes. Nothing in it
is hand-edited — the data sources are the source of truth, so the graph holds
no operator data and no second store of graph facts (D-9). Storage
conventions are owned by capability 007 (`specs/007-storage/data-model.md`);
the graph's tables are a new append-only migration (`sql/migrations/003_*.sql`)
under those rules. Terms follow `specs/glossary.md`.

Three ideas shape it:

1. **The graph is derived, full stop.** Chunk rows, edges and the extraction
   cache are rebuilt from entries, and nothing else writes them. A
   correction is made in the source document and arrives at the next sync —
   one truth, one path.
2. **Endpoints are entries, never strings.** Extraction resolves every
   triple's endpoints against the catalog before anything is stored
   (FR-REL-07); an edge points at entry ids, so no edge can dangle and no
   node is a name.
3. **The hub is computed, never stored.** An entity is a resolution over
   entries, assembled per question — there is no second registry of
   "things" beside entries.

## The picture

### What is stored — every row hangs off an entry

The catalog is the only truth; the graph layer is three derived tables
beside it, each keyed by entry ids that cascade with the entry.

```
            the catalog (capability 001/007)
            ┌──────────────────────────────────────────────┐
            │  entry          one row per source document  │
            │    id, source_id, type, data (JSONB),        │
            │    content_hash, source_version, …           │
            └───────┬───────────────┬──────────────┬───────┘
                    │ 1:N           │ N:M          │ 1:N
                    ▼               ▼              ▼
   ┌────────────────────┐ ┌──────────────────┐ ┌─────────────────────┐
   │ graph_chunk        │ │ graph_edge       │ │ graph_extraction    │
   │ (entry_id,         │ │ kind,            │ │ (entry_id,          │
   │  position) → text  │ │ subject → object │ │  content_hash,      │
   │                    │ │ prov_entry_id,   │ │  vocab_version)     │
   │ derived at sync    │ │ prov_position    │ │ → validated triples │
   │ (FR-CHK-01)        │ │                  │ │                     │
   │                    │ │ derived at sync  │ │ the model's output, │
   │ position IS the    │ │ (FR-REL-01);     │ │ cached by what      │
   │ adjacency: (e,1) → │ │ provenance on    │ │ produced it         │
   │ (e,2) → … (FR-CHK- │ │ every edge       │ │ (FR-REL-08)         │
   │ 04/05)             │ │ (FR-REL-03)      │ │                     │
   └────────────────────┘ └──────────────────┘ └─────────────────────┘
        all foreign keys → entry, ON DELETE CASCADE:
        a document's graph data dies with it (FR-REL-09),
        and a rebuild recomputes all three from entries + cache (FR-REL-04).
```

### What is asked — the graph as served for "What is Project X?"

Nodes are entries (documents), and two computed kinds — the entity hub and
topics — that resolve over entries. Chunks hang off their entry. Every
stored edge is a claim between two entries, attributed to the entry whose
text made it. Every node is located by its catalog record: path, summary,
fetch hint (FR-GRP-02). The graph relates; the catalog locates.

```mermaid
flowchart TD

    %% stored nodes — entries; every one is a catalog record (path, summary, hint)
    e2001["wiki-2001<br/>Gateway Service Architecture<br/>wiki / engineering"]
    e2044["wiki-2044<br/>Project X — Product Overview<br/>wiki / sales"]
    e2107["wiki-2107<br/>Project X — Design Files<br/>wiki / design"]
    e3302["wiki-3302<br/>Identity Service Runbook<br/>wiki / engineering"]

    %% derived nodes — chunks of wiki-2001, positioned at sync time
    c1["wiki-2001<br/>chunk 1<br/>Project X is the gateway…"]
    c2["wiki-2001<br/>chunk 2<br/>It depends on the identity…"]
    c3["wiki-2001<br/>chunk 3<br/>The platform team owns it."]

    %% computed node — the hub, resolved per question, never stored
    hub["Project X<br/>entity hub<br/>computed"]

    %% adjacency is the position: no rows, no arrows stored
    c1 -->|next| c2
    c2 -->|next| c3

    %% stored edges — one row per claim, with provenance (FR-REL-03)
    e2001 -->|"depends_on<br/>prov: wiki-2001 chunk 2"| e3302
    e2044 -->|"has_design<br/>prov: wiki-2044 chunk 1"| e2107

    %% computed resolution — hub over entries (FR-GRP-01/03); wiki-3302 is
    %% no facet: nothing in it names the entity
    hub -.->|facet| e2001
    hub -.->|facet| e2044
    hub -.->|facet| e2107

    classDef stored fill:#eef2fb,stroke:#5b6b8c,color:#1f2937
    classDef derived fill:#f8fafc,stroke:#5b6b8c,color:#1f2937
    classDef computed fill:#d9e3f4,stroke:#265aac,color:#1f2937
    class e2001,e2044,e2107,e3302 stored
    class c1,c2,c3 derived
    class hub computed
```

Reading the figure: solid arrows are stored rows — the two `graph_edge`
rows below, and adjacency read from chunk positions; dashed arrows are
computed at question time. The hub wears the accent colour because it is
never stored: a resolution over entry names, aliases and keywords. Topic
nodes work the same way — a keyword/topic hub is a computed resolution over
entries, served like an entity hub, with no table. Every endpoint of a
solid arrow is an entry id resolved before storage, never a name
(FR-REL-07), and an edge is served only when the caller can see both
endpoints (FR-REL-06).

### Sample data — the same example, row by row

One entity ("Project X"), three sources, four entries. Every value below is
a real row shape; ids are slugs of source and external id, per capability
001. The vocabulary example is `depends_on`, `has_design` — the configured
kinds may differ.

```
  entry (catalog — the truth; abbreviated)
  ┌────────────┬──────────┬───────────────────────────────────┬───────────────┐
  │ id         │ source   │ title                             │ content_hash  │
  ├────────────┼──────────┼───────────────────────────────────┼───────────────┤
  │ wiki-2001  │ wiki     │ Gateway Service Architecture      │ 9f2c…  (eng)  │
  │ wiki-2044  │ wiki     │ Project X — Product Overview      │ 41ab…  (sales)│
  │ wiki-2107  │ wiki     │ Project X — Design Files          │ e70d…  (design)│
  │ wiki-3302  │ wiki     │ Identity Service Runbook          │ c315…  (eng)  │
  └────────────┴──────────┴───────────────────────────────────┴───────────────┘

  graph_chunk (derived at sync; wiki-2001 shown)
  ┌────────────┬──────────┬──────────────────────────────────────────────────┐
  │ entry_id   │ position │ text                                             │
  ├────────────┼──────────┼──────────────────────────────────────────────────┤
  │ wiki-2001  │ 1        │ Project X is the gateway that fronts the         │
  │            │          │ organization's internal APIs.                    │
  │ wiki-2001  │ 2        │ It depends on the identity service for tokens.   │
  │ wiki-2001  │ 3        │ The platform team owns it.                       │
  └────────────┴──────────┴──────────────────────────────────────────────────┘
  adjacency is free: (wiki-2001, 1) ↔ (wiki-2001, 2) ↔ (wiki-2001, 3)
  — positions, no rows. A changed document replaces its rows wholesale.

  graph_edge (one row per claim; every arrow of the picture above)
  ┌────┬────────────┬────────────┬────────────┬────────────┬──────────────┐
  │ id │ kind       │ subject    │ object     │ prov_entry │ prov_position│
  ├────┼────────────┼────────────┼────────────┼────────────┼──────────────┤
  │  7 │ depends_on │ wiki-2001  │ wiki-3302  │ wiki-2001  │ 2            │
  │  8 │ has_design │ wiki-2044  │ wiki-2107  │ wiki-2044  │ 1            │
  └────┴────────────┴────────────┴────────────┴────────────┴──────────────┘
  row 7 says: gateway depends on identity — a claim made by wiki-2001's
  chunk 2. Both endpoints are entry ids resolved before storage (FR-REL-07);
  the unique key (kind, subject, object, prov) keeps one row per claim.

  graph_extraction (the cache; wiki-2001's last model output)
  ┌────────────┬──────────────┬───────────────┬──────────────────────────────┐
  │ entry_id   │ content_hash │ vocab_version │ triples (JSONB)              │
  ├────────────┼──────────────┼───────────────┼──────────────────────────────┤
  │ wiki-2001  │ 9f2c…        │ vocab-v1      │ [{"kind": "depends_on",      │
  │            │              │               │   "subject": "wiki-2001",    │
  │            │              │               │   "object": "wiki-3302",     │
  │            │              │               │   "prov_position": 2}]       │
  │ model: gateway-extractor · rejected_count: 1                             │
  └──────────────────────────────────────────────────────────────────────────┘
  rejected_count 1: the model also claimed "depends on Kafka" — no catalog
  entry named Kafka, so the triple was rejected and counted, never stored
  (FR-REL-02, FR-REL-07). The hash is part of the key: edit wiki-2001 at
  the source, the next sync gets a new content_hash and a new row; the old
  one is pruned (FR-REL-08/09).

  the answer — computed per question, from the rows above (never stored):

  kb_entity("Project X")  →
  ┌─────────────────────────────────────────────────────────────────────┐
  │ name: "Project X"   aliases: ["gateway", "main product"]            │
  │ facet  wiki/engineering — 2 entries                                 │
  │   · wiki-2001  Gateway Service Architecture   → kb_get("wiki-2001") │
  │ facet  wiki/sales — 1 entry                                         │
  │   · wiki-2044  Project X — Product Overview   → kb_get("wiki-2044") │
  │ facet  wiki/design — 1 entry                                        │
  │   · wiki-2107  Project X — Design Files       → kb_get("wiki-2107") │
  └─────────────────────────────────────────────────────────────────────┘
  "Project X" matched by name/alias/keyword normalization across the three
  sources' entries (FR-GRP-01/03); wiki-3302 is not a facet — nothing in it
  names the entity. Each facet ends in the exact call that reads the real
  document (FR-GRP-02). Delete wiki-2044 at the source, sync, and the sales
  facet is gone at the next rebuild — the graph holds nothing to fix.
```

Reading the document: **stored** means the three tables of the first
picture and the rows of the sample below; **computed** means the hub, the
topics and the facet grouping of the figure above — built per question from
stored data, so a question costs a database read and never a model call
(FR-GRP-04).

## Domain entities

### Chunk

One short excerpt of one document's body, kept in the graph layer only,
never in the entry (FR-CHK-01).

| Field | Type | Constraint |
|---|---|---|
| `entry_id` | text | The owning entry; required. |
| `position` | integer | 1-based order in the full document (FR-CHK-05); unique per entry. |
| `text` | text | Non-empty, capped per chunk; the excerpt itself. |

Adjacency is the position: chunk `(e, p)` is adjacent to `(e, p+1)`. No
separate adjacency rows are stored — FR-CHK-04's edges exist as soon as the
chunks are written at sync time, and a stored copy could only drift from
the positions it duplicates.

### Edge

One relation between two entries, with provenance (FR-REL-03).

| Field | Type | Constraint |
|---|---|---|
| `kind` | text | From the fixed vocabulary (FR-REL-02); anything else is rejected and counted. |
| `subject_entry_id`, `object_entry_id` | text | Resolved entry ids (FR-REL-07); unresolved triples never reach storage. |
| `prov_entry_id` | text | The entry whose text produced the edge. |
| `prov_position` | integer or none | The chunk position within that entry, when extraction ran from a chunk. |

Self-edges and duplicate `(kind, subject, object, prov)` rows are rejected
at the boundary — an edge is impossible to construct in an invalid state.

### Extraction (the cache)

One document's validated model output, stored keyed by what produced it —
the `entry_content` pattern one layer over (FR-REL-08).

| Field | Type | Constraint |
|---|---|---|
| `entry_id` | text | Part of the key. |
| `content_hash` | text | The entry's content hash (version included), part of the key. |
| `vocab_version` | text | Identifies the vocabulary and prompt; part of the key, so a vocabulary change cannot keep old-kind edges alive. |
| `triples` | JSONB | Validated edges (kind + resolved endpoints + provenance position); stored after validation, never raw model text. |
| `model` | text | Which model produced it. |
| `rejected_count` | integer | Triples rejected by vocabulary or endpoint resolution — counted, reported, never stored (FR-REL-02, FR-REL-07). |

A changed document means a new `content_hash` and a new row; the funnel
prunes the entry's stale rows in the same step (FR-REL-09). Rebuild reuses
every row whose hash still matches — re-extraction happens only for changed
documents (D-8).

### Entity hub (computed)

The answer shape of "what is X" (FR-GRP-01, FR-GRP-06). Never stored:

| Field | Shape |
|---|---|
| `name`, `aliases` | Resolved through normalization (FR-GRP-03) over entry names, aliases and keywords. |
| `facets` | One per source-and-team: `source_id`, `owner_team`, entry count, and the entries — each with its title and fetch hint under search's contract (FR-GRP-02). |

Visibility is applied before assembly: facets come only from entries the
caller can see; an entity with nothing visible reads not-found
(FR-GRP-05).

### Top-node score (computed)

The console's overview ranks nodes by connectivity: edges touching the
entry, plus entries whose names or aliases resolve to it (facet weight).
Ties break by entry id, so the ranking is deterministic. Capped — the API
has no unbounded route (FR-GRV-01, NFR-GRP-06).

## Tables (migration `003_*.sql`)

### `graph_chunk`

`entry_id` + `position` (primary key, foreign key to `entry` with cascade),
`text`. Written only by the sync funnel; replaced per entry on change,
dropped with the entry (FR-CHK-02, FR-REL-09).

### `graph_edge`

`id` (primary key), `kind`, `subject_entry_id`, `object_entry_id`,
`prov_entry_id` (foreign keys to `entry` with cascade), `prov_position`,
`created_at`. Indexes on `(subject_entry_id, kind)` and
`(object_entry_id, kind)` — the two traversal directions. Content compared
by value, never by id: a rebuild reproduces the content, not the row
numbers.

### `graph_extraction`

`entry_id`, `content_hash`, `vocab_version` (primary key), `triples`
(JSONB), `model`, `rejected_count`, `created_at`. Foreign key to `entry`
with cascade.

There is no fourth table: no curation store, no overlay, no hub registry
(D-9). The graph's whole persistent state is these three derived tables.

**Schema enforcement.** Every JSONB column is parsed into a frozen pydantic
model at both boundaries: triples are validated before they are written to
`graph_extraction`, and parsed into validated `Edge` values before any read
uses them. Dynamic keys may be worked with inside a boundary, but no graph
data crosses a boundary as a bare dict — same rule as the entry itself
(FR-ENT-06; constitution III). The vocabulary from `sources.yaml` is
validated by the sources editor before the extractor ever sees it.

### Grants

The catalog grants are untouched. The graph tables gain no write grant for
any human-facing role: the sync role writes them, the query and admin roles
read them — the console's graph surface is read-only end to end (FR-GRV-04).
A test proves no graph table is writable through the console.

## Ports

One port in `application/ports/`, implemented in `adapters/outbound/`,
constructed only in the composition root (NFR-GRP-03):

- **`GraphStore`** — the derived layer. Funnel side: `put_chunks`,
  `put_edges` (replaces the entry's provenance edges), `drop_entry_graph`,
  `put_extraction` / `get_extraction` / `prune_stale_extractions`. Read
  side: `top_nodes(limit)`, `neighbors(entry_id, limit)` — one hop, capped
  — and `rebuild_all()`, which runs in a single transaction so a reader
  sees the old graph or the new one, never half (FR-REL-04).

## Lifecycles

**Derived data** (all writes through the funnel, `reconcile_document`):
document seen → chunks written at positions, extraction cache consulted by
`(entry_id, content_hash, vocab_version)` → hit: edges restored from the
cached triples; miss: model call, validation, edges and cache row written
→ document changed: chunks and the entry's edges replaced, stale cache rows
pruned in the same step → document gone: all of it dropped (FR-REL-09).
A correction to a fact is a correction to the source document; the funnel
is the only way the graph changes.

**Rebuild**: one transaction. The edge layer is recomputed from the
surviving extraction cache (FR-REL-04): a cache row whose entry is gone or
whose `content_hash` moved on is skipped and counted. Chunk rows are left
alone — they are the documents' own text, and only a sync can recompute
them (the rebuild has no source access); re-sync a source to refresh them.
There is nothing to re-apply afterwards — the derived layer is the whole
graph.
