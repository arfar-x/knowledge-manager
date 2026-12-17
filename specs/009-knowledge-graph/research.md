# Research: Knowledge Graph

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md) | **Feeds**: [plan.md](plan.md)

Phase 0 research, asked for before any storage commitment: which graph
store, whether Apache AGE beats plain Postgres tables, and what to borrow
from LlamaIndex. The decisions these findings inform are D-2 through D-5 in
plan.md. Everything version- and maintenance-related was verified against
primary sources on 2026-12-17.

## Constraints the research had to satisfy

- The graph is a derived index built at sync time; the single writer is the
  scheduler pipeline. Entries stay the source of truth; the graph must be
  fully rebuildable from them (constitution IV).
- Scale: 10³–10⁴ nodes and edges, not millions. Reads are agent-driven,
  latency-sensitive, low-throughput, from Python.
- Every node and edge derives from entries carrying per-source visibility;
  queries must filter by visibility, fail-closed (constitution VIII).
- The team runs a small docker-compose stack on `postgres:15-trixie`; a
  separate graph server is a standing ops cost. "We don't want to complicate
  our system."
- License and maintenance health are first-class criteria.

## Q1 — Graph store landscape

| Option | Deployment | Language | License | Maintenance (verified 2026-12) | Fit |
|---|---|---|---|---|---|
| Plain Postgres tables | existing server | SQL | — | — | **Default.** Two tables + recursive CTE at this scale; visibility is a WHERE; rebuild is delete+reinsert; zero new ops. |
| Neo4j Community | server (JVM) | Cypher | GPLv3 | active — 2026.11.0, 10 Dec 2026 | The upgrade path: best docs, drivers, LlamaIndex integration. One more service. |
| FalkorDB | server (Redis module) | openCypher | SSPLv1 OR AGPLv3 | very active — v6.4.0, 15 Dec 2026 | Lightest server option; least boring; license terms need review. |
| Memgraph | server, in-memory | Cypher | BSL 1.1 — not open source | active | License friction; internal-use-only terms. |
| Kuzu | was embedded | Cypher | MIT | **dead** — repo archived 10 Oct 2025; team acquired by Apple; dropped by LlamaIndex | Do not build on it. |
| LadybugDB | embedded | openCypher | MIT-style | young Kuzu fork, active | Only live embedded option; governance young, storage format diverging. |
| JanusGraph / NebulaGraph | server cluster | Gremlin / nGQL | Apache 2.0 | slow OSS cadence | Worst ops fit; distributed scale not needed. |
| Apache AGE | PG extension | Cypher in SQL | Apache 2.0 | active — see Q2 | The middle path, examined in full below. |

**Verdict (Q1)**: plain Postgres tables are the right default at this scale
and question set. A graph database earns its ops cost only when (a) queries
routinely need 3+ hop traversals or path-finding, (b) the org wants Cypher
as a shared skill, or (c) graph+vector hybrids become a requirement. None
holds today. The `GraphStore` port (NFR-GRP-03) keeps every option
reversible.

## Q2 — Apache AGE vs plain Postgres tables

*(Asked directly on 2026-12-17; this is the deep comparison.)*

**What AGE is**: an Apache-2.0 PostgreSQL extension adding an openCypher
graph engine inside the existing database — "a single storage that handles
both the relational and graph data model". 5.0k stars, active under Apache
governance. Released per PostgreSQL major branch: 1.6.0 (Nov 2025), 1.7.0
(Jan–Feb 2026), 1.8.0 (Jul–Sep 2026 — still release candidates, pending
Apache PMC approval). Supported PG versions 11–18, **including the repo's
pinned PG 15** (a dedicated `PG15/v1.8.0-rc0` exists). Official
`apache/age` Docker image; Python, Go, Node and JDBC drivers. 1.8.0 brings
MERGE, row-level security, a variable-length-traversal (VLE) performance
overhaul, `shortest_path`/`all_shortest_paths`, composite vertex/edge
types, `agtype`↔`jsonb` casts and `pg_upgrade` helpers.

**Where AGE wins**:

- Cypher with variable-length traversal and shortest-path as first-class
  constructs: multi-hop and path questions in one query, where recursive
  CTEs get ugly.
- One server: no new service versus Neo4j — backup, restore, monitoring and
  the compose topology are unchanged.
- Hybrid SQL+Cypher is its design goal; joining graph results with
  relational data (visibility rules) is intended usage, and 1.8.0's casts
  and composite types make that join cheaper.
- Row-level security (1.7+) could in principle enforce visibility at the
  row level.

**Where AGE costs, concretely for this repository**:

1. **The database image changes.** The stack runs official `postgres:15-
   trixie` (compose.yaml, compose.test.yaml). AGE is not in it: adopt
   `apache/age` — and AGE then owns the base image, config defaults and
   update cadence of the stack's most critical service — or build a custom
   image and own a C-extension build (pg_config, per-PG-minor rebuilds).
   The test database changes with it.
2. **Connection and transaction semantics grow.** Every connection needs
   `LOAD 'age'` plus a search_path change; DDL-like calls are transactional
   writes. AGE's own README documents the psycopg v3 savepoint trap: a
   graph created inside `with conn.transaction():` vanishes when the outer
   transaction closes. The adapters' established psycopg patterns gain a
   second set of rules.
3. **Grants order collides with the init contract.** `CREATE EXTENSION age`
   must run before roles receive CREATE on the database, and `ag_catalog`
   ownership is a documented security trap. NFR-DEP-10 ("nothing but `kb
   init` creates roles, schema or grants") absorbs the extension's install
   order and a new precondition on `grants.sql`.
4. **Queries are strings.** Cypher lives in SQL dollar-quotes: no psycopg
   parameter binding inside the query, nothing for pydantic to validate on
   the query side — "models over dicts at every boundary" holds on results
   only.
5. **A second version axis.** A PG major upgrade means an AGE branch switch
   plus `pg_upgrade` helpers and backup warnings; extension upgrades bring
   their own scripts (1.6→1.7 creates indexes on large graphs; 1.6 demanded
   dropping and recreating GIN indexes). Append-only migrations gain an
   external dependency that moves independently.
6. **Maturity headroom.** Every 1.8.0 release is still an RC; 260 open
   issues; "always back up your database" upgrade warnings. Active and
   Apache-governed — but less boring than SQL the team already writes.

**What plain tables give up**: no Cypher; multi-hop is recursive CTEs (fine
at 1–2 hops, ugly past that); no graph visualization or tooling.

**Verdict (Q2)**: at the planned scale and question set — "who owns X",
"what depends on X", one to two hops — plain tables win. AGE's headline
wins are wins the feature does not use yet; its costs are paid on day one.
The requester noted (2026-12-17) that the service is not launched yet, so
the image swap and the version-axis cost are cheap now and cheap later —
that weakens costs 1 and 5 but not the verdict: costs 2, 3, 4 and 6 are
permanent code and contract costs that launch timing does not shrink, and
the Cypher wins stay unused at current scope. A pre-launch status makes a
later swap cheaper, not the swap necessary.
AGE is the right choice only when all of these hold: multi-hop questions
become core, the team wants Cypher, and a new service (Neo4j) is refused.
Even then Neo4j is the stronger version of that bet — fuller Cypher, a real
driver ecosystem, the best documentation; AGE's specific pitch is "Cypher,
but no new server". Both stay reachable behind the same port.

## Q3 — LlamaIndex: borrow the ideas, not the framework

LlamaIndex's `PropertyGraphIndex` (llama-index-core 0.14.26, MIT) extracts
`(subject, predicate, object)` triples per chunk and upserts them into a
property-graph store. Its `SchemaLLMPathExtractor` is the pattern worth
copying: strict `Literal` vocabularies for entity and relation types, a
mapping of entity type to allowed relations, Pydantic-structured outputs,
per-path validation — reject out-of-schema triples instead of storing them.

**Borrow**:

- Schema-guided extraction with a small controlled vocabulary and
  per-triple validation — the fail-closed philosophy applied to the model.
- Entity identity = normalized name **plus an explicit alias list** —
  better than LlamaIndex's name-as-id, which has no fuzzy matching, no
  alias summaries and no cross-chunk dedup (their own docs show dedup as a
  DIY post-pass). The entry model already carries `aliases`.
- Provenance on every edge back to the source entry (their
  `triplet_source_id`/`ref_doc_id`), enabling rebuild and cite-back.
- Parameterized template queries only; never free LLM-generated graph
  queries (their docs warn about text-to-Cypher risk too).
- Log-and-continue on model errors, so one bad chunk never ends a sync.

**Avoid**: the `llama-index-core` dependency itself (pulls nltk, tiktoken,
sqlalchemy, networkx…), JSON-file persistence, name-as-id resolution, free
text-to-Cypher, the ingestion-pipeline machinery, default node embedding.

**On `instructor`** (1.18.0, MIT — the evaluation parked as slice 2's first
step): it covers the extraction call — Pydantic `response_model`, retries
that feed validation errors back, provider abstraction. Chunking,
cross-chunk resolution, upserts and retrieval are hand-rolled regardless.
Nothing in LlamaIndex's approach requires a capability instructor lacks;
the hand-written JSON retry in `llm_summarizer.py` is the replacement
candidate if the evaluation confirms it.

## Revisit triggers — when to leave plain tables

Any of:

1. ~10⁵ edges, or traversal depth routinely past 2 hops;
2. a shipped relation feature whose queries CTEs make ugly (paths, cycles,
   variable-length);
3. graph-plus-vector hybrid queries becoming a requirement;
4. the org adopting Cypher as a shared skill.

Then: Neo4j Community first (Q1 shortlist); AGE only if "Cypher, but no new
server" wins that argument. Either way behind `GraphStore`, so the swap is
an adapter, not a rewrite.

## Sources

Verified 2026-12-17: Apache AGE README and releases page (github.com/apache/
age — per-PG-major branches, RC status, psycopg guidance, ag_catalog
ownership warning); Neo4j release notes and licensing; Memgraph BSL 1.1
(amended 2026-01-01); FalkorDB releases and license; Kuzu archived repo and
Apple-acquisition coverage; LadybugDB repository; Apache AGE project site;
LlamaIndex PropertyGraphIndex guide and entity-dedup customization guide;
instructor on PyPI; Neo4j on GQL/ISO 39075 background.