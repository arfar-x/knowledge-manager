# Data Model: Cross-Repo Facts

The derived code layer: what it stores and what it computes. Nothing in it is
hand-edited — the repositories are the source of truth, so the layer holds no
operator data; the only human input is a review decision, and a decision
dies when the evidence it judged moves. Storage conventions are owned by
capability 007 (`specs/007-storage/data-model.md`); this capability adds one
append-only migration (`sql/migrations/005_*.sql`) under those rules. Terms
follow `specs/glossary.md`.

Four ideas shape it:

1. **Everything is derived, keyed by commit.** The code map is the
   extractor's output for one repository at one commit; the code graph is
   built from it. A re-sync at an unchanged commit touches nothing; a new
   commit replaces the project's rows in one transaction, so a reader sees
   the old layer or the new one, never a partial one (FR-CGR-01, FR-CGR-05).
2. **Structure, never text.** Nodes carry kinds, labels and evidence —
   file, line, blob identity — so a caller can fetch the real resource. No
   column holds a code line; rationale nodes (docstring text) are dropped at
   the adapter (FR-CGR-03).
3. **The catalog stays pointers.** Each indexed repository gets exactly one
   `system` entry — a normal entry through the normal funnel, located at the
   repository's URL. The code layer holds no duplicate of it; it references
   it by source and project (FR-SYS-01).
4. **A decision is a lens, not a row of truth.** A review decision survives
   regeneration and is applied on read, but it stores the evidence version
   it judged; when the evidence moves, the decision stops applying and is
   cleared (FR-FCT-04, FR-COR-04).

## The picture

### What is stored — five tables, all derived

```
        the catalog (capability 001/007)                 sources.yaml (capability 002)
        ┌──────────────────────────────┐                 one source per repository
        │  entry                       │                 groups / roles ->
        │    one `system` entry per    │                 source_visibility
        │    indexed repository,       │                        │
        │    located at the repo URL   │                        │ visibility of every row below
        └──────────────────────────────┘                        │
                                                                ▼
   ┌─────────────────────┐   built from   ┌─────────────────────────────────────┐
   │ code_map            │ ─────────────► │ code_node / code_edge               │
   │ (source_id,         │                │ the derived code graph:             │
   │  project_path) PK   │                │ nodes: endpoint, job, queue, event, │
   │ commit, draft JSONB │                │ topic, producer, consumer, service, │
   │                     │                │ file, function, class, module —     │
   │ extractor output    │                │ each with kind, label, evidence     │
   │ for one commit;     │                │ (file, line, blob)                  │
   │ replaced on a new   │                │ edges: call, import, route, emit,   │
   │ commit, in one      │                │ subscribe, relay, … with confidence │
   │ transaction         │                │ and evidence; cross-repo edges name │
   └─────────────────────┘                │ both ends' repositories             │
                                          └─────────────────────────────────────┘
                                                                │ facts inferred at sync
                                                                ▼
   ┌─────────────────────┐    judged by   ┌─────────────────────────────────────┐
   │ review_decision     │ ◄───────────── │ fact                                │
   │ (item_kind,         │                │ an inferred claim: kind, subject,   │
   │  item_key) PK       │                │ object, contract grade (explicit /  │
   │ action, correction, │                │ inferred), confidence, evidence,    │
   │ evidence_at         │                │ conditions, the repositories it     │
   │                     │                │ names                               │
   │ the human lens      │                │                                     │
   └─────────────────────┘                └─────────────────────────────────────┘
```

### What is asked — the impact walk

A target (a path, an endpoint or a symbol) resolves to node(s); the walk
reads every edge whose `to` end is a visited node — the consumers — marks
each hop direct (level 1) or transitive, and stops at the caps, at a cycle,
or at a source the caller cannot see (the invisible part reads not-found,
never denied). Results group per project; each project's `system` entry
attaches its owning team when the catalog holds one; conditions stored on
facts surface along the walk.

```mermaid
flowchart TD
    t["endpoint /v1/&lt;area&gt;/&lt;resource&gt;/list<br/>repo-a · evidence: routes/api.php L42"]
    w["worker function<br/>sync_resource()<br/>repo-c · evidence: tasks/sync.py L18"]
    f["web function<br/>fetchResource()<br/>repo-b · evidence: api/client.ts L7"]

    t -->|"call · EXTRACTED<br/>repo-b calls repo-a's endpoint"| f
    w -->|"call · INFERRED"| t

    classDef stored fill:#eef2fb,stroke:#5b6b8c,color:#1f2937
    class t,w,f stored
```

Reading the figure: the walk starts at the endpoint node and climbs the
edges pointing at it — `fetchResource()` in repo-b (direct) — then climbs
from those (the worker's `sync_resource()`, transitive through a second
edge). Every row names its repository; a caller who cannot see repo-b never
sees that hop exists (FR-CGR-06, FR-ANS-04).

### Sample data — the same example, row by row

Two repositories, one endpoint. Values are real row shapes; the path is the
placeholder style research.md established.

`code_map`:

| source_id | project_path | commit | draft | extracted_at |
|---|---|---|---|---|
| `gitlab-core` | `example-org/repo-a` | `9f2c1ab…` | *(validated extractor draft: nodes, edges, url references)* | `2026-12-18T10:00:00Z` |

`code_node` (excerpt — one row per structural node):

| source_id | project_path | node_key | kind | label | evidence |
|---|---|---|---|---|---|
| `gitlab-core` | `example-org/repo-a` | `endpoint:/v1/<area>/<resource>/list` | endpoint | `/v1/<area>/<resource>/list` | `{"file": "routes/api.php", "line": 42, "blob": "3e8d…"}` |
| `gitlab-core` | `example-org/repo-a` | `app_http_listresource` | function | `listResource()` | `{"file": "app/Http/ResourceController.php", "line": 17, "blob": "a11b…"}` |
| `gitlab-core` | `example-org/repo-b` | `apps_web_src_api_fetchresource` | function | `fetchResource()` | `{"file": "apps/web/src/api/client.ts", "line": 7, "blob": "c05f…"}` |

`code_edge` (excerpt — a cross-repo call; `from` lives in repo-b, `to` in
repo-a, and the row names both):

| source_id | project_path | relation | from_key | to_source_id | to_project_path | to_key | confidence | evidence |
|---|---|---|---|---|---|---|---|---|
| `gitlab-core` | `example-org/repo-b` | call | `apps_web_src_api_fetchresource` | `gitlab-core` | `example-org/repo-a` | `endpoint:/v1/<area>/<resource>/list` | EXTRACTED | `{"file": "apps/web/src/api/client.ts", "line": 7, "blob": "c05f…"}` |

`fact` (phase 2 — one row per inferred claim):

| fact_key | kind | subject | object | grade | confidence | repos | evidence | evidence_at |
|---|---|---|---|---|---|---|---|---|
| `7d41…` | consumes | `example-org/repo-b` | `/v1/<area>/<resource>/list` | inferred | 0.82 | `{gitlab-core}` | `{"file": "apps/web/src/api/client.ts", "line": 7}` | `9f2c1ab…` |

`review_decision` (phase 2 — the human lens; one row per judged item):

| item_kind | item_key | action | correction | evidence_at | decided_by | decided_at |
|---|---|---|---|---|---|---|
| `fact` | `7d41…` | reject | *(null)* | `9f2c1ab…` | `operator` | `2026-12-19T09:00:00Z` |

The `system` entry itself is a normal catalog row (capability 001): type
`system`, `source_id` = the GitLab source, `external_id` = the project path,
location kind `gitlab` with the repository URL, so it resolves through the
existing entity machinery and its fetch hint points at the real repository
(FR-SYS-01, FR-SYS-02).

## Port models (the boundary shapes)

Frozen pydantic models, `extra="forbid"`; validation lives in the models,
not the callers (constitution III):

- **`CodeNodeDraft`** — `node_key`, `kind` (single token ≤ 64 chars),
  `label`, `evidence` (file, line, blob identity). The kind floor: endpoint,
  job, queue, event, topic, producer, consumer, service; the extractor's
  symbol kinds pass through (file, function, class, module, external).
- **`CodeEdgeDraft`** — `relation` (single token), `from_key`, `to_key`,
  `confidence` (extracted / inferred / ambiguous).
- **`UrlRef`** — `value` (a path-like string literal at a call site),
  `file`, `line`. Recorded per repository at extraction; matched against
  every indexed repository's endpoints at build time (plan P-2).
- **`CodeMapDraft`** — `nodes`, `edges`, `url_refs`, `commit`. What the
  extractor must produce; `code_map.draft` stores exactly this, validated.
- **`FactDraft`** — `kind` (must be in the console-managed vocabulary —
  FR-FCT-05), `subject`, `object`, `grade` (explicit / inferred),
  `confidence`, `evidence`, `conditions`, `repos`.
- **`Decision`** — `item_kind`, `item_key`, `action` (accept / reject /
  correct), `correction` (json, when correct), `evidence_at`, `decided_by`.

## Visibility

Every row names its repository (`source_id` + `project_path`; a fact names
all repositories in `repos`). The visibility rule is capability 005's,
unchanged (FR-CGR-06, FR-ANS-04):

- a code-graph row is visible exactly when its repository's source is
  visible to the caller — the `source_visibility` predicate, applied per
  row and at every hop of a walk;
- a cross-repo edge is visible when both ends' sources are visible (the
  FR-REL-06 pattern);
- a fact is visible when every repository it names is visible;
- invisible reads as not-found — an answer with nothing visible is
  indistinguishable from a nonexistent target.

A source with no `source_visibility` row is visible to nobody (the existing
fail-closed rule carries over unchanged).

## Grants

`grants.sql`: `kb_reader` gains SELECT on all five tables (the query path
reads them; FR-CGR-07 and the answer tools run on the reader role).
`grants_admin.sql`: `kb_admin` gains SELECT on all five and **no write
grant on any of them** — decisions enter only as `sync_request` rows the
scheduler carries out (SC-008, proven by a grants test).