# Contract: The MCP Tools

The agent's door. One listener: `MCP_HOST`:`MCP_PORT` (default 8322), path
`/mcp`, streamable HTTP. The server exposes exactly the tools FR-MCP-01
names -- all read-only (amended by capabilities 009 and 010, which added
`kb_entity`, `kb_related`, `kb_impact` and `kb_trace` the same way).

## Authentication and caller resolution

- Without OIDC configuration the endpoint carries no authentication and is
  published on loopback by default (capability 008); every caller is
  anonymous and sees only unrestricted sources (FR-VIS-10, capability 005).
- With it, every request carries a bearer token the server verifies
  (capability 005, FR-AUTH). Who is asking is decided by a replaceable
  function handed to the server (`resolve_caller`) from the verified token —
  never by anything else in a request (FR-MCP-04). The server accepts no
  per-user variables or credentials beyond the token.

## `kb_search`

Finds which documents answer a question.

| Argument | Type | Required | Notes |
|---|---|---|---|
| `queries` | list of strings | yes | The question as the user phrased it. |
| `catalog_queries` | list of strings | yes | The same question rewritten in the catalog's language(s), named in the tool's description. Both lists are searched and fused. A call whose `catalog_queries` has no non-blank phrase returns a structured `bad_argument` error that says what to pass, not a search (FR-MCP-05). |
| `types` | list of strings | no | Restrict to these entry types. |
| `tags` | list of strings | no | Restrict to these tags. |
| `limit` | integer | no | Maximum hits. |
| `include_summary` | boolean | no | Return each hit's summary. Off by default: hits are lean pointers, and the description gives the model the escalation path (refine, `kb_get`, or ask for summaries) (FR-SRCH-12). |
| `language` | string | no | Narrow hit titles to this language; an entry without it keeps every language it has. Omitted: every language the entry has (FR-SRCH-13). |

Returns lean hits -- identity, title, tags, url, the fetch hint and the stale
flag, no summaries unless `include_summary` is set -- plus the normalized
queries actually searched.

When a graph store is wired, the answer may also carry `relations`: at most
five edges touching the hits, each the anchoring hit, the kind, its direction
from that hit, and the other endpoint's id and title -- never content or the
claim's excerpt. Ordered by hit rank, deduplicated, visible-endpoint-only
(FR-REL-06), and inside the database like the search itself (FR-SRCH-14).
`kb_related` is the deep dive; `relations` is the preview.

## `kb_related`

What relates to one entry, as bounded context.

| Argument | Type | Required | Notes |
|---|---|---|---|
| `id` | string | yes | The entry id. |
| `kinds` | list of strings | no | Restrict to these relation kinds. |
| `limit` | integer | no | Maximum neighbours per page; the store caps regardless. |
| `offset` | integer | no | Where to start reading the neighbours -- the previous page's `next_offset` (FR-REL-13). |

Returns the entry, its neighbours (kind, direction, provenance, a bounded
excerpt of the claim's source, and a fetch hint for the other side) and its
own positioned excerpts. Neighbours page by `limit` in the store's one
order; `next_offset` is null on the last page, so walking it reproduces the
full list with no gaps or duplicates (FR-REL-13). An edge appears only when
both of its entries are visible to the caller (FR-REL-06).

## `kb_get`

Reads one entry in full, by id.

| Argument | Type | Required | Notes |
|---|---|---|---|
| `id` | string | yes | The entry id. |
| `offset` | integer | no | Where to start reading a kept document's text. |

Triggers a lazy refresh when the entry is stale (FR-REC-10); for a source
that keeps text, returns one page of the document's text with the page's
offset, total length, truncated flag, original size and next offset
(FR-CNT-08, capability 001).

## Error shape (FR-MCP-03)

A tool returns a **structured error rather than raising** when the catalog
is unreachable or an argument is invalid — `{"error": {"type": ...,
"message": ...}}` — so an agent can tell its user the catalog is
unavailable and carry on, instead of an exception failing the whole turn
over a search that was only meant to add context.

## Descriptions (FR-MCP-02, FR-CNT-13)

Each tool's schema describes its arguments well enough for a model to call
it correctly without reading the specification. The framework takes only a
docstring's summary line as a tool's description, so everything a model
needs in order to call a tool correctly is passed explicitly as the
description; per-argument help comes from the docstring's `Args:` section.
`kb_get`'s description tells an agent to answer from `content` when present,
to say when it is truncated and point to the location for the rest, and
otherwise to follow the fetch hint or location. A test asserts both
properties, because this is silent when it regresses.