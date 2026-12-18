# Contract: The Cross-Repo Answer Tools

The agent's door, extended. Capability 003's contract
(`specs/003-front-doors/contracts/mcp-tools.md`) and the graph tools'
contract (`specs/009-knowledge-graph/contracts/mcp-tools.md`) still hold:
authentication and caller resolution, the structured-error shape (FR-MCP-03),
the description rules (FR-MCP-02), and "nothing a model can call writes"
(IX). Every tool here is read-only (FR-ANS-06); every answer is assembled
from stored data — no model call at question time (FR-ANS-03, NFR-CRF-01).

The tools are independent doors: an impact miss never blocks a trace call,
and neither requires a search first.

## `kb_impact` (phase 1)

Answers "what breaks if I change this?" — the structural half of the impact
question, over the code graph alone.

| Argument | Type | Required | Notes |
|---|---|---|---|
| `target` | string | yes | A route path (`/v1/...`), an endpoint, or a symbol name — as the asker phrased it. |
| `depth` | integer | no | How many hops to climb; the store caps regardless (FR-ANS-05). |
| `limit` | integer | no | Maximum results; the store caps regardless. |

Returns the walk's result (FR-ANS-01, FR-ANS-02):

- `target` — the resolved node(s): kind, label, owning project, evidence
  (file, line, blob identity). A target matching nothing, or nothing the
  caller can see, reads `not_found` — indistinguishable from a nonexistent
  target (FR-ANS-04).
- `hops` — every consumer found, each with its kind, label, the relation and
  evidence of the edge that connects it, its owning project, and a marker:
  `direct` (level 1) or `transitive`.
- `projects` — the same hops grouped per project; each group names the
  project's `system` entry and its owning team when the catalog holds one.
- `truncated` — whether the depth or result cap stopped the walk, with the
  caps that applied.

Conditions stored on facts (phase 2 onward) surface alongside the hops they
attach to; until facts exist, the field is empty.

The description tells the agent: this is the structural blast radius of a
path, endpoint or symbol — each hop is a claim with evidence pointing at the
real code; follow the evidence or `kb_get` the project's entry before
relying on a hop.

## `kb_trace` (phase 3)

Answers "what happens when X?" — flow and event-trace questions over facts,
code-graph edges and catalog documents (FR-ANS-03).

| Argument | Type | Required | Notes |
|---|---|---|---|
| `start` | string | yes | An event name, a topic, or a route path — the point the asker asks from. |
| `direction` | string | no | `downstream` (default: what consumes/relays it onward) or `upstream` (what produces/raises it). |

Returns the path: an ordered chain of hops — each a node (event, topic,
endpoint, job, service), its owning project and team, the relation that
connects it (emits, subscribes, relays, …), and the evidence of every hop.
A chain crossing a visibility boundary stops there; the invisible remainder
never appears (FR-ANS-04). The answer is deterministic assembly — the asking
agent writes the prose and the advice (FR-ANS-03).

The description tells the agent: this traces one event or path through
services, topics and teams; each hop is stored evidence, and a stopped chain
means the trace reached its end — or a boundary it cannot show.

## Error shape

Both tools return the structured error of FR-MCP-03 rather than raising —
an invalid `target` or `start`, or an unreachable store, comes back as
`{"error": {"type": ..., "message": ...}}`, and the agent carries on. An
empty or invisible result is not an error: it is the `not_found` shape
above, because a fail-closed answer must not reveal that more exists.