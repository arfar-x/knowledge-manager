# Contract: The Console's Graph Surface

The operator's door for the graph, extending capability 006's contract
(`specs/006-admin-console/contracts/routes.md`). All of 006's universal
rules hold for these routes: session authentication (401 without it), the
1 MiB body bound, no secrets in any response. The surface is **read-only** —
every route is a safe method, and no route writes graph or catalog data
(FR-GRV-04): the sources are the source of truth, so a correction is made
in the source document and arrives at the next sync (D-9).

The console sees every source (FR-VIS-12): the RBAC filtering of
FR-CHK-06 and FR-REL-06 governs the model-facing doors, not this surface
(FR-GRV-03).

## Routes

| Route | Method | Purpose |
|---|---|---|
| `/api/graph/top` | GET | The overview: top nodes ranked by connectivity, capped, deterministic ties (FR-GRV-01). An optional `q` term narrows the list to entries whose title — in any language — contains it case-insensitively; an exact title match ranks before a partial one (FR-GRV-05). The `limit` argument is bounded by the store; there is no route that returns the whole graph — the heavy case cannot happen by accident (SC-007). |
| `/api/graph/nodes/{entry_id}` | GET | One node's detail: its catalog record (path, summary, catalog info), chunk count, edge count, and the fetch hint (FR-GRV-02). |
| `/api/graph/nodes/{entry_id}/relations` | GET | The bounded one-hop expansion: neighbours with kind, direction, provenance, and catalog link; chunk neighbours carry their excerpt (FR-GRV-02, NFR-GRP-06). |
| `/api/graph/nodes/{entry_id}/chunks` | GET | The node's chunks with their positions — the detail panel's document view (FR-CHK-05). |

## What is deliberately absent

- **No write route of any kind.** The view is read-only by design; a test
  asserts the route set — every `/api/graph/*` route is GET, and the admin
  role holds no write grant on any graph table (FR-GRV-04, SC-006).
- **No full-graph route.** The view is overview-first, details-on-demand;
  a test asserts the route set so the absence cannot regress silently
  (FR-GRV-01, SC-007).
- **No rebuild route in v1.** Rebuild writes the derived tables, which the
  console's role cannot touch — and should not: rebuild belongs to the
  operator tools. It is a `kb` CLI verb (the CLI sees every source,
  FR-VIS-12, and prints one JSON document, X); the console's graph page
  links to it for the after-a-config-change case (D-8's ops note).
