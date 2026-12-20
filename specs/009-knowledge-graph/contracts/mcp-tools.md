# Contract: The Graph's MCP Tools

The agent's door, extended. Capability 003's contract
(`specs/003-front-doors/contracts/mcp-tools.md`) says the server exposes
exactly two tools; this capability amends FR-MCP-01 in the change that adds
the graph tools — the spec, not the code, records the exception (D-6).
Everything 003's contract says still holds: authentication and caller
resolution, the structured-error shape (FR-MCP-03), the description
rules (FR-MCP-02), and "nothing a model can call writes" (IX).

The flow is retrieve-then-decide: an agent MAY call a graph tool first with
no search before it. Results carry each node's catalog path, and the agent
decides whether to follow it — `kb_get` for the full record, or a live
source tool via the fetch hint. The doors are independent: a graph miss
never blocks or requires a search call.

## `kb_entity` (slice 1)

Answers "what is X?" — the anchor question.

| Argument | Type | Required | Notes |
|---|---|---|---|
| `name` | string | yes | The thing to ask about — a project, system, product, topic or term, as the asker phrased it. |
| `limit` | integer | no | Maximum entries per facet; the candidate pool caps regardless (FR-GRP-07). |

Returns one entity hub: the resolved name, its aliases, and the facets of
entries describing it, grouped by source and owning team — each entry with
its title, its counts, and its fetch hint under search's contract
(FR-GRP-01, FR-GRP-02, FR-GRP-06). Assembled from stored data alone; no
model call at question time (FR-GRP-04). An entity with no visible entry
reads not-found, indistinguishable from a nonexistent one (FR-GRP-05).

The hub is an orientation call, not a catalogue listing (FR-GRP-07): each
facet carries a bounded sample of its entries by default, the facet's
`entry_count` says how many matched in total, and the hub's `truncated`
flags when any facet was sampled. `limit` raises the sample when the full
list is genuinely needed.

The description tells the agent: use this to ask about one thing; a
not-found here means the catalog does not know the name — try `kb_search`
with the question as the user phrased it.

## `kb_related` (slice 2)

Answers "what relates to X?" and returns related context.

| Argument | Type | Required | Notes |
|---|---|---|---|
| `id` | string | yes | The entry id to relate from. |
| `kinds` | list of strings | no | Restrict to these relation kinds from the vocabulary. |
| `limit` | integer | no | Maximum neighbours; the store caps regardless (NFR-GRP-06). |

Returns the neighbours as compact context: each with its kind and
direction, its provenance entry, and — for a chunk neighbour — the excerpt
text, never the whole document (FR-CHK-03). Every neighbour carries its
catalog record's path and fetch hint. An edge is returned only when the
caller can see both endpoints (FR-REL-06).

The description tells the agent: neighbours are claims extracted from
documents, each attributable to its source entry; follow the fetch hint or
`kb_get` to read the real document before relying on a claim.

## Error shape

Both tools return the structured error of FR-MCP-03 rather than raising —
an invalid `name` or `id`, or an unreachable store, comes back as
`{"error": {"type": ..., "message": ...}}`, and the agent carries on.
