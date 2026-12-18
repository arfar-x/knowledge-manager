# Contract: The Review Queue (admin surface)

The console's surface over inferred data — the read end of the
correction-feedback pipeline (FR-COR-01, FR-COR-02). The console never
writes generated data: review actions are `sync_request` rows, the table the
admin role may write (the established source-request pattern), and the
scheduler is the only process that touches facts or decisions.

Session rules are capability 006's; handlers are async, one event-loop
thread, one database connection (the admin app's existing rules).

## `GET /api/review`

Lists facts in the review queue: doubtful inferred facts with no applied
decision (FR-COR-04, FR-COR-05). Explicit-grade facts never appear — they
are live without review (FR-FCT-02).

Query parameters: `limit` (capped), `cursor` (opaque; pagination only —
no full-table route exists, the overview-first rule capability 009 set).

Returns rows of: `fact_key`, `kind`, `subject`, `object`, `grade`,
`confidence`, `evidence` (file, line, blob), `repos`, and the stored
decision's `action`/`decided_at` when one exists and still applies. A
decision whose evidence version moved reads as no decision — pending is the
absence of an applied decision, never a state to clear.

## `POST /api/review/{fact_key}/decision`

Body: `{"action": "accept" | "reject" | "correct", "instructions": string?}`
(`instructions` required with `correct`, capped in length).

The route writes one `sync_request` row — kind `review_fact`, payload
naming the fact, the action and the instructions — and returns the request
id. It writes nothing else; there is no route that writes a fact, a decision
or a code-graph row (the grant test proves it, SC-008).

The scheduler carries the request out: `accept` stores the decision (the
fact goes live); `reject` stores it (the fact stays on disk, excluded from
answers — nothing a reject stores is destroyed, FR-COR-04); `correct` runs
one re-extraction round with the instructions — used once, then blanked from
the request payload so the text never persists into later re-extractions
(FR-COR-03) — and stores the decision beside the fact.

## Routes that must not exist

No route creates, updates or deletes facts, code-graph rows, code maps or
decisions. The route-set test asserts: every `/api/review*` route is either
a safe method or a decision-enqueue (a write to `sync_request` only), and
the admin role holds no write grant on `code_map`, `code_node`, `code_edge`,
`fact` or `review_decision`.