# Research: Cross-Repo Facts (design record)

**Date**: 2026-12-18 | **Status**: Accepted | **Feeds**: [spec.md](spec.md)

This document records the design decisions for cross-repo facts, the spike
evidence behind them, and the questions that remain for the plan. It follows the
pattern of `specs/009-knowledge-graph/research.md`: decisions first, evidence
beside each, open questions named honestly.

## What the feature is for

The system infers how code repositories relate — explicit contracts and
dynamic behaviour — stores the results, and answers questions that span
repositories. Three question shapes are the acceptance tests, in the
operator's own words:

1. **Impact** — "what breaks if I change the api/v1/list endpoint, which
   the backend service makes requests to and redirects the response to the
   frontend?" The answer names the backend's call sites, the redirect
   behaviour, the affected frontend, and what each of the three projects
   must change.

(Repository names are generalised throughout — "the backend repo", "the web
repo", "the worker service", "the export API" — because this repository
must not name the deployments that run it. The spike was run on the real
ones.)
2. **Flow** — "how does project X do Y?" A narrative of the flow, built from
   stored facts and graph paths.
3. **Event trace** — "Event-X is raised in the AI team's service A; the web
   team's backend consumes it via a topic and produces RequestListOfX for
   the frontend." The answer traces the path across teams, services and
   topics. (These repos use Celery+Redis and RabbitMQ, not Kafka; the
   example defines the shape — broker-agnostic — not the literal broker.)

The system supplies the path, the facts, the teams and the stored edge
cases. The agent that asks writes the prose and the advice. No model runs
at question time (the query path stays model-free, per the constitution).

## Decisions

### D-1 — Extraction runs graphify inside kb's sync

graphify (Graphify-Labs/graphify, Apache-2.0, PyPI name `graphifyy`) is the
code-extraction pipeline. kb's sync runs it for each GitLab repo. Each
repo's `graph.json` is kept with the commit id it was built from. There is
no CI involvement.

- graphify parses code locally with tree-sitter (no tokens spent on code);
  the semantic pass is the optional LLM part and runs during sync only.
- graphify gets its file tree from GitLab's archive endpoint — one tarball
  request per repo, the same read-only PAT the GitLab source already uses,
  a temp directory, no git binary. This matches the existing adapter's
  API-only approach (`gitlab_source.py` never clones).
- graphify is pinned as a dependency or shipped as a tool in the server
  image — spec-time question (see Open questions).
- graphify's own query commands (`path`, `explain`, `affected`) are not
  used by kb. kb stores the graph and does its own traversals, because
  every hop must pass the visibility filter (D-4).

### D-2 — Change detection is the sync's existing way

Commit diff gives changed paths; blob SHAs give per-file identity. When
code moves, **every fact that touches the changed paths — as evidence, as
consumer or as provider — goes back through the extraction pipeline.** The
pipeline decides the outcome; an old human decision never masks a new
version of the evidence. (Precedent: the extraction cache skips rows whose
content hash moved on; the graph cache already behaves this way.)

### D-3 — Important code stays in the graph; the catalog keeps pointers

Code artifacts (APIs, state machines, data models, workflows, business
logic, queues, background jobs, events, brokers, migrations, deployment
model) are **not** catalog entries. They live in a new derived **code graph
layer** beside the existing entry graph:

- **Nodes**: endpoints, jobs, queues, events, topics, producers,
  listeners/consumers, services.
- **Edges**: calls, imports, emits, subscribes, routes-via,
  relays/redirects/transforms.
- Structure only — never code lines. Evidence is a pointer: file, line,
  blob SHA, clickable URL.
- Rebuilt per commit from `graph.json`.
- Visibility follows each source's groups, exactly as the entry graph does
  (the pattern exists for entries; this extends it, it does not invent it).
- Not part of `kb_search`. Answer tools traverse the code graph directly.

Storage: plain Postgres tables — the same default the entry graph settled
on, and bounded recursive walks over 10³–10⁴ rows with sparse cross-repo
edges need nothing more. A dedicated graph database earns its ops cost only
under the revisit triggers capability 009's research defined: queries
routinely needing 3+ hop traversals or path-finding, Cypher becoming a
shared organisational skill, or a graph+vector hybrid becoming a requirement.

The catalog's role for code is what it already is everywhere: the general
path to the real resource.

### D-4 — One catalog entry per repo/service, type `system`

Each repo or service gets one catalog entry — type `system` (an established
type in `specs/001-catalog-core/data-model.md`), location = the repo's URL.
This makes "Project X" resolvable through the existing entity/hub machinery
(the glossary's **Entity**: "one thing the catalog can be asked about …
resolved from entry names, aliases and keywords. Never stored"). Team
attribution needs no code analysis: entries already carry `owner_team`,
and `team` is an existing entry type.

### D-5 — Facts are inferred claims; they ride the correction pipeline

A **fact** is an inferred claim — a consumer, a provider, an endpoint
served, a condition, a convention — with evidence: file, line, blob SHA.
Facts are neither catalog items (they are not searched in `kb_search`) nor
a new entity type. Fact inference produces candidate structure in the code
graph layer, tagged with the pipeline's confidence; a human decision about
a fact lives in the correction pipeline (D-6). The exact row shape is a
spec-time question (Open questions).

### D-6 — The correction-feedback pipeline is a system feature

Instead of a fact-specific review mechanism, the system gets a general
**correction-feedback pipeline** for anything it infers; facts are its
first served type. It generalizes the Override pattern — "generated content
stays generated; the human decision is stored beside it, survives
regeneration, applies on read, and is cleared when the evidence moves"
(`specs/glossary.md`, Override). Later data types can join without
redesign: graphify's AMBIGUOUS edges, LLM-extracted document edges.

The mapping onto existing machinery:

| Review state | Mechanism |
|---|---|
| doubt | the pipeline's confidence flag; rides with the generated data |
| pending | no decision stored yet — the queue is a query, not a state machine |
| accept | decision stored beside the data; the structure goes live |
| reject | decision stored; structure leaves the answers; nothing destroyed |
| correct | admin instructions to the model, or a retry with default instructions |

- Correction is **one-shot**: each correction round uses the system's
  standard instructions, or fresh ones the admin gives. (A standing
  instruction that rides along on future re-extractions is deferred — see
  the deferred section.)
- Accept/reject/correct run as **request kinds** on the existing sync queue
  (`RequestKind`), so the console still never writes; the scheduler carries
  the action out (the rule that governs every console action).
- When evidence moves, the decision clears (D-2). A decision never masks a
  new version of the evidence.

### D-7 — Contract grade: explicit artifact beats inference

The spike found the web repo generates its API client from OpenAPI
(`@hey-api/openapi-ts`); the generated `types.gen.ts` holds every contract
path as a string literal. Contracts therefore come in two grades, and the
fact layer records which grade a fact came from:

1. **Explicit artifact** (OpenAPI spec, generated client) — deterministic,
   no model. Such facts are strong enough to stay live without human review.
2. **Inferred from code** (call sites, decorators) — the semantic pass,
   with confidence tags. Such facts follow the doubt flag into the review
   queue (D-6).

Both grades ride the same correction pipeline; they differ only in default
confidence.

### D-8 — Answering is deterministic assembly

Answers are assembled from facts, code-graph edges and catalog documents —
no model at question time. **Impact is a transitive walk**: direct consumers
first (each with file/line/blob evidence), then transitive consumers, the
full blast radius, marking direct and transitive hops. Results are grouped
per project with teams attached (`owner_team`), and stored conditions and
edge cases surface along the walk, not only at the changed endpoint. The
relation vocabulary must carry relay behaviour ("redirects the response to
the frontend") as first-class kinds, because a structural call edge shows
that the backend calls an API but not what it does with the response.

The walk needs a stopping rule: follow consumer edges to exhaustion, or a
depth cap — spec-time knob (Open questions). Cycle handling likewise.

### D-9 — New relation kinds join the closed vocabulary

consumes, serves, emits, subscribes, relays, redirects, transforms and
similar kinds are added to the vocabulary the console manages. The
vocabulary stays a closed set managed via the console, never LLM-proposed.

### D-10 — Deferred: instructions riding along on re-extraction

See the deferred section below. Documented fully so a later builder does
not re-derive it. Not built now.

## Spike evidence (2026-12-18)

graphify 0.9.131 (`uv tool install graphifyy`), `extract --code-only
--no-cluster` (no LLM, offline) on four real repos. Outputs kept in
`/tmp/opencode/kb-spike/` (scratch, not committed).

| Repo | Stack | Nodes | Edges | Notes |
|---|---|---|---|---|
| backend repo | PHP/Laravel | 16,174 | 38,982 | 2,115 INFERRED edges; 293 files yielded no symbols (config/permission/lang data files) |
| web repo | TS monorepo | 15,318 | 50,935 | 560 indirect_call, 169 dynamic_import — dynamic dispatch captured |
| worker service | Python/Celery | 4,364 | 9,517 | docstring rationale nodes extracted deterministically |
| export API | Python/FastAPI | 1,377 | 2,231 | clean clone; api/worker split visible |

**Verified:**

- **HTTP call sites survive the AST pass**: a file-download helper
  `--calls--> requests [EXTRACTED]`, with file and line on the edge.
  External modules are first-class nodes; call edges carry evidence.
- **Background jobs**: a task function carries the `@task` decorator edge,
  and its call site shows the dispatch (`endpoint_handler --calls-->
  worker_task`).
- **Dynamic behaviour**: `dynamic_import` and `indirect_call` relations —
  conditional dispatch is captured, not lost.
- **Confidence tagging works**: every edge carries EXTRACTED or INFERRED
  (code-only runs show both; AMBIGUOUS is expected from the semantic pass —
  unproven, see Open questions). The pipeline-confidence → review-queue
  design maps directly onto it.
- **Docstring meaning**: rationale nodes carry the docstring's own
  description of what the code does — deterministic, no LLM. Summary
  material.
- **Real brokers exist**: the worker service runs Celery on Redis with a
  RabbitMQ driver option; the export API's worker sends broker
  notifications. Events/queues/topics are real node kinds in this
  ecosystem.
- **Scale is manageable**: 1.4k–15k nodes per repo. Cross-repo fact edges
  are sparse, so transitive impact walks stay small.

**Gaps found, with deterministic fixes:**

1. **URL literals inside decorators are dropped.** A route decorator
   `@router.post("/<resource>")` produced `handler() --references--> post`;
   the path literal is not in the graph. Fix: a small deterministic pass
   over route registrations and generated clients recovers the paths — no
   model needed. The impact question matches on these recovered paths.
2. **K8s manifests fail AST** (YAML is not a code grammar). Fix: already in
   the plan — the deployment model comes through the docs path (catalog
   entries for manifests), not the code graph.

**The contract finding (D-7)**: the web repo's generated client proves the
explicit contract exists — paths such as `/v1/<area>/<resource>/list` and
parameterised `/v1/<area>/<resource>/{id}/retry`, over a base URL of a
configured API host plus `/api/`. Where the OpenAPI artifact lives for the
backend repo is an open question (no OpenAPI package found in its
`composer.json`).

## What this reuses (and what is genuinely new)

Reused, unchanged:

- The write funnel (`reconcile_document.py`) for everything that becomes an
  entry — including the new `system` entries (D-4).
- The Override pattern as the shape of a decision (D-6) — the pipeline
  generalizes it, it does not replace it.
- The sync queue and `RequestKind` for console actions (D-6).
- The extraction cache's hash-gated re-extraction (D-2).
- The graph tables' philosophy (`graph_edge`, `graph_chunk`,
  `graph_extraction`): derived, rebuildable, visibility-filtered.
- The entity/hub name resolution (D-4).
- The GitLab source's API-only access and blob SHAs (D-1, D-2).

Genuinely new:

- The code graph layer (D-3) — a derived layer beside the entry graph.
- The correction-feedback pipeline (D-6) — decisions stored beside any
  inferred data type.
- Fact records (D-5) — shape at spec time.
- The answer tools (D-8) — deterministic walks over stored data.

Constraints this repository imposes on all of it: dependencies point
inward; no model on the query path; the console never writes; migrations
are append-only; a spec requirement row and a test exist before the code;
the service stays self-contained (graphify is an outbound adapter, built
only in the composition root).

## Open questions — what the spec settled, what remains

The spec ([spec.md](spec.md)) settles the behavioural half of each
question; the rest are plan-level decisions for the implementation.

| # | Question | Settled by | Remains |
|---|---|---|---|
| 1 | Fact row shape (D-5) | FR-FCT-01/03: facts are derived rows with a stable fact key — never entries, never searched | which table holds them — an implementation decision |
| 2 | Where the contract artifact lives (D-7) | FR-FCT-02 grades facts by contract source | per-repository artifact location — a deployment detail |
| 3 | Extractor shipping | — (implementation detail) | dependency vs tool install — an implementation decision |
| 4 | Impact-walk stopping rule (D-8) | FR-ANS-04/05: visibility at every hop, depth and result caps, cycles terminate | cap values — configuration |
| 5 | Relay-fact elicitation | FR-CGR-02 makes relay/redirect/transform first-class edges | prompt design — the fact-inference phase |
| 6 | Ambiguous-tag behaviour | FR-COR-05: uncertain items surface in the review queue | extractor-side confirmation — the fact-inference phase |
| 7 | `system` entry lifecycle (D-4) | FR-SYS-01: one entry per repo, through the write funnel | auto-created vs operator-added — an implementation decision |

## Deferred: instructions riding along on re-extraction

**The idea.** When an admin corrects a fact with instructions ("this call
site is a health probe, not a business flow"), today the instructions are
one-shot: the next re-extraction uses the standard system instructions, or
fresh ones from the admin. The deferred idea makes a correction **standing
guidance**: it is stored with the fact and passed to every future
re-extraction of that fact, until the admin clears it.

**Why it is deferred.** It adds a second kind of stored state — guidance
that survives regeneration, beside the decision that is cleared when
evidence moves. The base pipeline (D-6) already solves the harder half
(decisions beside generated data). Building both at once doubles the
review-loop surface before it has proven itself on real facts.

**The distinction a later builder must keep.** A *decision* (accept/reject/
correct) is one-shot and clears when the evidence moves (D-2). *Guidance*
(instructions) is standing, admin-managed, and never auto-cleared — it is
input to the pipeline, not an outcome of it. If guidance were auto-cleared
like a decision, admins would lose their standing corrections on every
re-sync; if decisions were standing, old verdicts would mask new evidence.

**What a later implementation must decide.**

- Instruction scope: per fact, or per source (one instruction covering many
  facts of one repo)?
- Whether instructions apply to accept/reject outcomes too, or only to
  re-extraction prompts.
- Where guidance is stored: beside the fact record, or as a source-level
  setting the pipeline reads.
- How the admin clears or edits standing guidance in the console — the
  correction-feedback pipeline's console surface already needs a form; this
  extends it, it does not add a second one.

## Phasing

1. **Index + code graph.** Sync runs graphify per GitLab repo; `graph.json`
   cached per repo+commit; the code graph layer is built from it; `system`
   entries exist for the repos. Ships first because everything else reads
   from it. Acceptance: "what is in repo X" is answerable through the code
   graph.
2. **Facts + correction pipeline.** Fact inference through the funnel;
   request kinds for accept/reject/correct; decisions stored beside
   generated data; doubt flags route to the review queue; re-extraction on
   code change (D-2). Ships when the review loop works end to end on the
   spike repos.
3. **Answer tools.** Impact walk, flow assembly, event trace (D-8). Ships
   when all three acceptance questions are answerable from the spike
   repos' data.

Each phase follows the repo's spec-first flow: requirement rows in
`spec.md` with tests claiming them, then implementation.