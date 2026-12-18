# Feature Specification: Cross-Repo Facts

**Created**: 2026-12-18

**Status**: Accepted

**Input**: User description: the catalog should infer how code repositories
relate to each other — explicit contracts and dynamic behaviour — remember
the results, and answer questions that span repositories: what breaks if a
given endpoint or path changes, how a project does a given thing, and what
happens across services when an event occurs. The design decisions and the
extraction evidence behind them are in [research.md](research.md). Code
stays in the graph; the catalog keeps pointers. Inferred data rides a
general correction-feedback pipeline, of which cross-repo facts are the
first served type.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Map a repository (Priority: P1)

An operator adds a code repository as a source. Sync extracts its code map
— structure, never code text — keeps it keyed by the repository's commit,
and builds a code graph from it: endpoints, jobs, queues, events, topics,
producers, consumers and services as nodes; calls, imports, emits,
subscribes, routes and relays as edges. Every row carries evidence — file,
line, blob identity — pointing at the real resource. The repository also
gets exactly one catalog entry of type `system`, so "project X" resolves
through the existing entity machinery.

**Why this priority**: Everything else reads from this layer. It is the
safe, deterministic slice: no model required for the structural map, no
review loop, no new entity types.

**Independent Test**: Feed a fixed code map into the builder over a seeded
repository; assert nodes and edges with evidence pointers, the system
entry's existence, visibility filtering, and an exact rebuild. No model,
no network.

**Acceptance Scenarios**:

1. **Given** a repository synced at commit C, **when** the code graph is
   built, **then** every node and edge carries evidence naming file, line
   and blob identity, and the layer holds no code text (FR-CGR-01,
   FR-CGR-02, FR-CGR-03).
2. **Given** a repository whose commit has not changed, **when** sync runs
   again, **then** no extraction happens and no rows are rewritten
   (FR-CGR-01).
3. **Given** a caller who cannot see the repository's source, **when** the
   code graph is queried, **then** no row from that repository appears,
   directly or through a neighbour (FR-CGR-06).

---

### User Story 2 - Ask what a path or endpoint touches (Priority: P1)

An agent asks what calls, imports or consumes a given path, endpoint or
symbol — within and across the repositories it can see. The answer is a
bounded reverse walk over the code graph: direct consumers first, each with
its evidence, grouped by project. This is the structural half of the
impact question; it needs no facts and no review loop.

**Why this priority**: It delivers the impact question's skeleton on the
deterministic layer alone, proving the walk, the grouping and the
visibility rules before the semantic layer exists.

**Independent Test**: Seed a code graph with a known consumer set across
two repositories, one of them invisible to the caller; ask what a path
touches; assert the visible consumers with evidence, grouped, and nothing
invisible.

**Acceptance Scenarios**:

1. **Given** a changed path with direct consumers in two projects, **when**
   an agent asks what it touches, **then** the answer names each consumer
   with file and line evidence, grouped by project (FR-CGR-07, FR-ANS-02).
2. **Given** a consumer in a source the caller cannot see, **when** the
   same question is asked, **then** that consumer does not appear, and the
   answer does not reveal that it exists (FR-ANS-04).
3. **Given** a graph containing a cycle, **when** the walk runs, **then**
   it terminates within the configured bounds (FR-ANS-05).

---

### User Story 3 - Infer facts and review them (Priority: P2)

During sync, the extraction pipeline infers cross-repository facts — who
consumes which endpoint, which service serves which path, what relays a
response onward, under what conditions a call happens. Each fact carries
evidence, a confidence tag and a contract grade: explicit (derived from a
contract artifact such as an OpenAPI document) or inferred (derived from
code analysis). Explicit-grade facts stay live without review; doubtful
inferred facts wait in a review queue. An operator accepts, rejects or
corrects them; the decision is stored beside the fact, survives
regeneration, and is cleared when the fact's evidence moves — a code change
sends the affected facts back through the pipeline, and no old decision
masks a new version of the evidence.

**Why this priority**: Facts are what make the semantic half of the
questions answerable, but their quality is unknown until they run on real
repositories, and the review machinery must exist before they do.

**Independent Test**: Run inference against a fake pipeline over seeded
repositories; assert facts stored with grade and confidence, the review
queue's contents, accept/reject/correct carried as queue requests, and a
decision clearing when the evidence version changes. No model, no network.

**Acceptance Scenarios**:

1. **Given** an explicit contract artifact between two repositories,
   **when** sync runs, **then** the facts derived from it are graded
   explicit and live without review (FR-FCT-02).
2. **Given** an inferred fact the pipeline flags as doubtful, **when** the
   queue is read, **then** the fact appears with its evidence and
   confidence, and no decision is stored for it (FR-COR-01, FR-COR-05).
3. **Given** a fact with a stored reject decision, **when** the repository
   changes a file the fact's evidence names, **then** the decision is
   cleared, the fact re-enters the pipeline, and the new version is judged
   on its own (FR-FCT-04, FR-COR-04).
4. **Given** an operator correcting a fact with instructions, **when** the
   correction runs, **then** it is carried as a queue request, the retry
   uses those instructions once, and the instructions are not kept for
   later re-extractions (FR-COR-02, FR-COR-03).

---

### User Story 4 - Ask the cross-repo questions (Priority: P2)

An agent asks the three acceptance questions: "what breaks if I change this
endpoint, which another service requests and relays the response onward to
a frontend?"; "how does project X do Y?"; "what happens when event X is
raised in one team's service, consumed across a topic by another team's
backend, and produced onward to a frontend?". Answers are assembled
deterministically from facts, code-graph edges and catalog documents — no
model at question time. The impact answer is a transitive walk: direct
consumers, then transitive consumers, the full blast radius, grouped per
project with owning teams attached, stored conditions and edge cases
surfacing along the way. The flow and event-trace answers return the path
through services, topics and teams. The agent that asks writes the prose
and the advice.

**Why this priority**: The full questions need the fact layer (story 3) to
be worth anything; the structural skeleton already ships with story 2.

**Independent Test**: Seed facts, code-graph edges and catalog entries for
a three-repository flow including a relay and an event; ask each of the
three questions; assert the assembled answers — paths, evidence, teams,
edge cases — and that nothing was computed by a model at question time.

**Acceptance Scenarios**:

1. **Given** a changed endpoint consumed by one service that relays the
   response to a frontend in another project, **when** an agent asks what
   breaks, **then** the answer names the direct call sites with evidence,
   the relay behaviour, the transitive consumers, and what each involved
   project must change (FR-ANS-01, FR-ANS-02).
2. **Given** an event raised in one team's service, consumed via a topic by
   another team's backend, **when** an agent asks what happens when the
   event occurs, **then** the answer traces the path across services,
   topics and teams, with each hop's evidence (FR-ANS-03).
3. **Given** the model endpoint is down, **when** any answer is assembled,
   **then** it is served unchanged from stored data (NFR-CRF-01).

---

### Edge Cases

- Extraction fails on one repository → that repository's map is skipped and
  reported; the run finishes (the bad-document rule applied to code).
- The code map is rebuilt after a refactor that deletes code → rows for the
  old commit are replaced, not merged; a rebuild reproduces the layer
  exactly (FR-CGR-05).
- A fact's evidence moves but the fact survives re-inference → the old
  decision stays cleared; the new version enters review only if doubtful.
- A walk reaches a source the caller cannot see mid-hop → the walk stops at
  that boundary; the answer shows the visible part and never the invisible
  one (fail closed).
- A relation kind outside the console-managed vocabulary is inferred →
  rejected and counted, never stored (FR-FCT-05).
- A repository contains no code (documentation only) → no code map; the
  documents flow through the normal sync path unchanged.
- The contract artifact disappears from a repository → previously explicit
  facts lose their grade at the next re-inference and are judged as
  inferred.
- Two repositories declare the same contract differently → both facts are
  stored with their own evidence; the contradiction surfaces in answers
  rather than being resolved silently.

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered. Statuses:
`done` (implemented, test-claimed), `partial`, `planned`, `deferred`.

### Code map and code graph — `FR-CGR`

| id | Requirement | Status |
|---|---|---|
| FR-CGR-01 | Sync MUST extract a code map for each configured code repository — during sync only, never on the query path — and MUST keep it keyed by the repository's commit; a re-sync at an unchanged commit MUST NOT re-extract or rewrite its rows. | planned |
| FR-CGR-02 | The code graph MUST be built from the stored code map and MUST hold structural nodes — endpoint, job, queue, event, topic, producer, consumer, service — and structural edges — call, import, emit, subscribe, route, relay, redirect, transform. It MUST hold structure, never code text. | planned |
| FR-CGR-03 | Every code-graph row MUST carry evidence — file, line, and the blob identity of the version it was extracted from — so a caller can fetch the real resource; the layer MUST NOT store code lines. | planned |
| FR-CGR-04 | Endpoint route paths MUST be recovered deterministically — from contract artifacts and route registrations — so path-based questions can match endpoints without inference. | planned |
| FR-CGR-05 | The code graph MUST be fully derivable and rebuildable from the stored code maps: a rebuild MUST replace per-commit rows in a single transaction, so a reader sees the old layer or the new one, never a partial one. | planned |
| FR-CGR-06 | Code-graph rows MUST obey capability 005's visibility model as their RBAC: a row is visible exactly when its source repository's source is visible to the caller (the pattern FR-CHK-06 and FR-REL-06 establish for entries, extended to this layer). No new authorization concept is introduced. | planned |
| FR-CGR-07 | The direct consumers and dependencies of any code-graph row MUST be retrievable through a read-only door, bounded in result count and filtered by visibility (FR-CGR-06). | planned |

### System entries — `FR-SYS`

| id | Requirement | Status |
|---|---|---|
| FR-SYS-01 | Each indexed code repository MUST have exactly one catalog entry of type `system`, located at the repository's canonical URL, created through the single write funnel — never around it. | planned |
| FR-SYS-02 | The `system` entry MUST resolve through the existing entity-name resolution, so a question about the project anchors to it like any other entity (FR-GRP-01). | planned |

### Facts — `FR-FCT`

| id | Requirement | Status |
|---|---|---|
| FR-FCT-01 | A fact MUST be an inferred claim — a consumer, a provider, a served endpoint, a relay, a condition, a convention — carrying evidence and a pipeline confidence tag. Facts MUST NOT be catalog entries and MUST NOT appear in search results. | planned |
| FR-FCT-02 | Every fact MUST record its contract grade: explicit (derived from a contract artifact such as an OpenAPI document) or inferred (derived from code analysis). Explicit-grade facts MUST be live without human review by default; doubtful inferred facts MUST enter the review queue. | planned |
| FR-FCT-03 | Facts MUST carry a stable fact key, so re-sync updates the existing fact rather than duplicating it. | planned |
| FR-FCT-04 | When a commit's changes touch a path, every fact touching that path — as evidence, as consumer or as provider — MUST re-enter the extraction pipeline. A stored decision MUST NOT mask a new evidence version: the decision clears, and the pipeline judges the new version on its own. | planned |
| FR-FCT-05 | Fact relation kinds MUST come from the console-managed closed vocabulary; a kind outside it MUST be rejected and counted, never stored (the rule FR-REL-02 establishes). | planned |

### Correction-feedback pipeline — `FR-COR`

| id | Requirement | Status |
|---|---|---|
| FR-COR-01 | The system MUST provide a correction-feedback pipeline for inferred data: a decision — accept, reject or correct — stored beside the generated item, surviving regeneration, applied on read, and cleared when the item's evidence moves. It generalizes the override pattern beyond entries; existing entry overrides MUST keep working unchanged. | planned |
| FR-COR-02 | Review actions MUST be carried as sync-queue request kinds; the console MUST NOT write generated data or decisions directly (the console-never-writes rule). | planned |
| FR-COR-03 | A correction MUST be one-shot: each correction round uses the standard extraction instructions or fresh instructions supplied with the action. Instructions MUST NOT persist into later re-extractions unless a future capability says otherwise. | planned |
| FR-COR-04 | Pending MUST be a query — the absence of a stored decision — not a state. Reject MUST leave the generated row intact and exclude it from answers; accept MUST make it live. Nothing a reject stores is ever destroyed. | planned |
| FR-COR-05 | Items the pipeline flags as uncertain — including edges tagged ambiguous by the extractor — MUST surface in the review queue with their evidence and confidence. | planned |

### Answer tools — `FR-ANS`

| id | Requirement | Status |
|---|---|---|
| FR-ANS-01 | An impact question MUST be answered as a transitive walk: direct consumers first, each with evidence, then transitive consumers — the full blast radius — with direct and transitive hops marked. | planned |
| FR-ANS-02 | An impact answer MUST group results per project, attach owning teams from catalog data, and surface stored conditions and edge cases along the walk. | planned |
| FR-ANS-03 | Flow and event-trace questions MUST be answered by deterministic assembly over facts, code-graph edges and catalog documents — no model call at question time. | planned |
| FR-ANS-04 | Every hop of every walk MUST pass the visibility filter: rows the caller cannot see MUST NOT appear, directly or transitively, and an answer with nothing visible MUST read as not-found, indistinguishable from a nonexistent target. | planned |
| FR-ANS-05 | Walks MUST be bounded — a depth cap and a result cap — and cycles MUST terminate; a dense graph MUST NOT be able to stall the database with unbounded exploration. | planned |
| FR-ANS-06 | Answer tools MUST be read-only front doors; nothing they expose MAY write the catalog, the code graph or the decision store (the nothing-a-model-can-call-writes rule). | planned |

### Non-functional — `NFR-CRF`

| id | Requirement | Status |
|---|---|---|
| NFR-CRF-01 | Answer assembly MUST wait on nothing but the catalog database — the guarantee search makes (NFR-PRF-02): with the model endpoint down, every stored answer is served unchanged. | planned |
| NFR-CRF-02 | Extraction cost MUST scale with the repositories and commits a run processes, never with the size of the catalog. | planned |
| NFR-CRF-03 | The code graph MUST sit behind a port in `application/`, so the store is a replaceable adapter and no use case names a database (the rule NFR-GRP-03 establishes). | planned |
| NFR-CRF-04 | The layer MUST be designed for 10³–10⁴ nodes per repository and sparse cross-repo facts; plain relational tables are the default, and a dedicated graph database is out of scope until a revisit trigger in [research.md](research.md) is met. | planned |

### Key Entities

- **Code map**: one repository's structural extraction at one commit —
  structure and evidence pointers, never code text. Derived; cached per
  commit; the rebuild source for the layer below.
- **Code graph node / edge**: structural structure with evidence and
  visibility. Derived; rebuildable; never hand-edited.
- **Fact**: an inferred claim with evidence, confidence and contract grade.
  Derived; keyed by a stable fact key; never a catalog entry.
- **Decision**: a human accept/reject/correct stored beside generated data.
  Survives regeneration; applied on read; cleared when evidence moves.
- **System entry**: the catalog's anchor for a repository — its general
  path to the real resource. A normal entry; the write funnel is the only
  door.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A seeded repository yields code-graph rows whose every
  evidence pointer resolves to a real file and line, and a full rebuild
  reproduces the layer exactly — the integration suite deletes, rebuilds,
  and compares.
- **SC-002**: A re-sync at an unchanged commit performs zero extraction and
  rewrites zero rows — asserted by call counts on the extractor port.
- **SC-003**: Across the visibility matrix of the in-memory fakes, no
  invisible row appears in any answer, directly or transitively; an answer
  with nothing visible reads as not-found.
- **SC-004**: An impact answer for a seeded change names direct consumers,
  transitive consumers, per-project grouping and owning teams — and
  terminates on a graph containing a cycle.
- **SC-005**: A doubtful fact appears in the review queue; accept, reject
  and correct — carried as queue requests — change what is served; a
  rejected fact's row survives the rejection.
- **SC-006**: A code change touching a fact's evidence clears its decision
  and re-runs inference; an old decision never masks a new evidence
  version.
- **SC-007**: With the model endpoint down, structural answers are served
  unchanged and semantic extraction is reported as failed, never fatal.
- **SC-008**: The console's surface over this feature is provably
  read-only: a test asserts every route is a safe method and the admin
  role holds no write grant on any code-graph or decision table.

## Assumptions

- Extraction reuses the GitLab source's read-only credentials and archive
  access; no new credential and no git binary on the server.
- The semantic pass reuses the same model endpoint as summarization; no new
  credential. The structural code map needs no model at all.
- The extractor is a swappable adapter behind a port; the specific tool is
  an implementation detail, and its output schema never leaks past the
  adapter boundary.
- Visibility reuses capability 005's source `groups` and `roles` — the
  pattern FR-CHK-06 establishes — extended to code-graph rows; no new
  identity or permission concept.
- The code graph is plain relational tables; capability 009's storage
  decision (NFR-GRP-04) carries over, and its graph-database revisit
  triggers apply here too.
- The correction-feedback pipeline generalizes the override pattern; the
  existing entry-override mechanism is untouched and keeps working.
- Broker-agnostic by design: topics, queues and exchanges are node kinds;
  no specific messaging product is assumed.
- Standing instructions that ride along on a fact's future re-extractions
  are deliberately out of scope (FR-COR-03); the design record documents
  them for a future capability.