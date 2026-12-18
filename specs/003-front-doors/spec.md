# Feature Specification: Front Doors

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

Two doors into the catalog: the CLI — the operator's door, one JSON document
per invocation, exit 0 for anything handled — and the MCP server — the
agent's door, exactly two read-only tools, structured errors instead of
raises. The contracts are [contracts/cli.md](contracts/cli.md) and
[contracts/mcp-tools.md](contracts/mcp-tools.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Operate the catalog from scripts (Priority: P1)

An operator or a cron job drives the catalog from the shell. Every command
prints exactly one JSON document, success or failure alike, and exits 0 for
anything handled — so a script never has to tell "the tool failed" from "the
tool reported a failure". Failures an operator can act on come back as a
structured error naming what failed, never a traceback.

**Why this priority**: The CLI is how everything else is driven and
monitored; the one-JSON contract is what makes it scriptable at all.

**Independent Test**: Run a handled failure (a bad argument, an unreachable
dependency) and a success; verify both print one JSON document and exit 0,
and that human-facing output went to stderr.

**Acceptance Scenarios**:

1. **Given** any handled outcome, including a reported error, **when** the
   CLI runs, **then** it prints exactly one JSON document to stdout and
   exits 0 (FR-CLI-01).
2. **Given** no database or a malformed argument, **when** the CLI runs,
   **then** the failure is reported as a structured error naming what failed,
   never as a traceback (FR-CLI-03).

---

### User Story 2 - Answer "is this thing working" without SQL (Priority: P1)

The operator runs `status` to see what the catalog contains — entry counts by
source and type, soft-deleted count, override count, applied migrations,
recorded gaps — and `check` to see whether each dependency is actually usable
(the database, the summarizer endpoint, the source configuration), with the
unusable one named rather than left to be discovered by a sync that quietly
produces undescribed entries.

**Why this priority**: The two commands are the operational health surface;
`check` exists because a summarizer that answers but ignores the request
format fails silently.

**Independent Test**: Point the configuration at a dead endpoint; run
`check`; verify it names the summarizer. Run `status`; verify the counts
match the database.

**Acceptance Scenarios**:

1. **Given** a dependency that is unusable, **when** `check` runs, **then**
   it names that dependency rather than leaving it to be discovered by a
   failing sync (FR-CLI-05).
2. **Given** a catalog with entries, overrides and gaps, **when** `status`
   runs, **then** it reports counts by source and type, soft-deleted count,
   override count, applied migrations and recorded gaps (FR-CLI-04).

---

### User Story 3 - An agent searches and reads through MCP (Priority: P1)

An AI client calls `kb_search` with the question as the user phrased it plus
the question rewritten in the catalog's language(s) — both lists searched and
fused — and `kb_get` for one entry in full, with its kept text paged when the
source keeps text. A tool that cannot complete returns a structured error
rather than raising, so an agent can tell its user the catalog is
unavailable and carry on.

**Why this priority**: This is the service's primary consumption path
(goals G1, G2); the error-shape rule is what keeps a failed lookup from
failing the agent's whole turn.

**Independent Test**: Call `kb_search` with one blank `catalog_queries`
phrase; verify a structured `bad_argument` error that says what to pass, not
a search. Call `kb_search` with real phrasings; verify fused hits with fetch
hints. Stop the catalog database; verify a structured error, not a raise.

**Acceptance Scenarios**:

1. **Given** a search request, **when** it runs, **then** exactly the
   tools `kb_search` and `kb_get` are exposed, both read-only (FR-MCP-01,
   as amended by capability 009, which adds `kb_entity` and `kb_related`).
2. **Given** a model that has read nothing but the schemas, **when** it
   calls a tool, **then** the arguments are described well enough to call
   correctly, and `kb_search` accepts several query strings in one call
   (FR-MCP-02).
3. **Given** an unreachable catalog, **when** a tool is called, **then** a
   structured error is returned rather than a raise, so the agent says so
   and carries on (FR-MCP-03).
4. **Given** a `catalog_queries` list with no non-blank phrase, **when**
   `kb_search` is called, **then** a structured `bad_argument` error naming
   what to pass is returned, not a search (FR-MCP-05).
5. **Given** a request carrying a bearer token, **when** the server handles
   it, **then** nothing in the request beyond the token decides who is
   asking — that is the replaceable resolver's job (FR-MCP-04).

---

### User Story 4 - Record CLI work the way scheduled work is recorded (Priority: P2)

A `sync` run from the CLI is recorded like a scheduled one, with trigger
`cli`, so the run history is one story regardless of who started it.

**Why this priority**: Run history completeness; small but load-bearing for
`status` and the console.

**Independent Test**: Run `kb sync --source X`; verify the run appears in the
history with trigger `cli` and the same fields a scheduled run records.

**Acceptance Scenarios**:

1. **Given** a CLI `sync`, **when** it completes, **then** it is recorded
   like a scheduled run with trigger `cli` (FR-CLI-06).

### Edge Cases

- An unknown command or argument exits 2 with usage text on stderr, before
  any JSON document exists — argument-parser errors are the one exception to
  the one-JSON rule (KD-001).
- The CLI's entry point can raise a traceback for a genuine bug; handled
  failures never do (FR-CLI-03, KD-002).
- A search `limit` has no minimum or maximum — any integer is accepted
  (capability 001, KD-003 there).
- The MCP listener binds loopback by default and carries no authentication
  unless OIDC is configured (capability 005/008); without it every caller is
  anonymous and sees only unrestricted sources (FR-VIS-10, capability 005).
- Tool descriptions are passed explicitly, because the framework takes only
  a docstring's summary line — a property a test asserts, because it is
  silent when it regresses (FR-MCP-02).

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### CLI — `FR-CLI`

| id | Requirement | Status |
|---|---|---|
| FR-CLI-01 | The CLI MUST print exactly one JSON document to stdout for every invocation, success or failure alike, and MUST exit 0 for any handled outcome — including a reported error. | done |
| FR-CLI-02 | The CLI MUST expose, at minimum: search, get, override (set and clear), gaps, migrate, and status. | done |
| FR-CLI-03 | A failure the operator can act on (no database, a malformed argument) MUST be reported as a structured error naming what failed, never as a traceback. | done |
| FR-CLI-05 | A `check` command MUST report whether each dependency is actually usable — the database, the summarizer endpoint, the source configuration — and name the one that is not, rather than leaving it to be discovered by a sync that quietly produces undescribed entries. | done |
| FR-CLI-06 | A `sync` run from the CLI MUST be recorded like a scheduled one (FR-SCH-08, FR-SCH-09), with trigger `cli`. | done |
| FR-CLI-04 | `status` MUST report what the catalog actually contains — entry counts by source and type, soft-deleted count, override count, the applied migrations, and the recorded gaps — so "is this thing working" is answerable without SQL. | done |

### MCP server — `FR-MCP`

| id | Requirement | Status |
|---|---|---|
| FR-MCP-01 | The MCP server MUST expose exactly the tools `kb_search`, `kb_get`, `kb_entity` and `kb_related`, all read-only. (Amended by capability 009, D-6: the two graph tools join the original pair in the change that adds them; capability 010 adds `kb_impact` and `kb_trace` the same way; nothing a model can call writes.) | done |
| FR-MCP-02 | Each tool's schema MUST describe its arguments well enough for a model to call it correctly without reading the spec, and `kb_search` MUST accept several query strings in one call. | done |
| FR-MCP-03 | A tool MUST return a structured error rather than raising when the catalog is unreachable, so an agent can say so and carry on instead of failing the turn. | done |
| FR-MCP-04 | The server MUST NOT accept per-user variables or credentials beyond the bearer token FR-AUTH verifies: the catalog is shared, and there is nothing user-specific for a caller to supply. Who is asking is decided by a replaceable function handed to the server (FR-VIS-10) from the verified token, not by anything else in a request this server reads itself. | done |
| FR-MCP-05 | `kb_search` MUST require `catalog_queries`: the same question rewritten in the catalog's language(s) (`SUMMARY_LANGUAGES`), named in the tool's description. Both `queries` and `catalog_queries` are searched and fused. A call whose `catalog_queries` has no non-blank phrase MUST return a structured `bad_argument` error that says what to pass, not search. A schema-required argument is what makes a model translate a question out of the user's language; prose in a description does not. | done |

### Key Entities

- **CLI output document**: the one JSON document every invocation prints;
  shape owned by each command.
- **Tool schema**: what a model sees — description, per-argument help; the
  contract a model calls through.
- **Structured error**: the agent's door's failure shape — `{error: {type,
  message}}` — never a raised exception.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Every handled CLI invocation, success and failure alike, emits
  exactly one JSON document on stdout and exit code 0 (FR-CLI-01).
- **SC-002**: A model reading only the two tool schemas can call
  `kb_search` correctly, including supplying `catalog_queries` in the
  catalog's language (FR-MCP-02, FR-MCP-05).
- **SC-003**: With the catalog database stopped, a tool call returns a
  structured error and the agent's turn completes (FR-MCP-03).

## Assumptions

- Scripts consume the CLI's stdout as JSON; stderr is free for humans.
- MCP clients surface structured tool errors to their model rather than
  crashing the session.
- The bearer-token verification itself is capability 005's; this capability
  only consumes the resolved caller (FR-MCP-04).

## Known Defects and Gaps

### Defects

- **KD-001** (FR-CLI-01): Argument-parser errors — an unknown command or an
  unknown argument — exit 2 with usage text on stderr and print no JSON
  document. The one-JSON contract holds only for handled outcomes; a typo in
  a command name breaks a script's parsing. Status: Accepted as current
  behavior.
- **KD-002** (FR-CLI-02): `FR-CLI-02` claims a `migrate` command that does
  not exist; database preparation lives in `init` (capability 007). The row
  is kept verbatim as written; the requirement's intent is met by `init`,
  `status`, `check` and `sources`. Status: Accepted as current behavior
  (stale requirement text).
- **KD-003** (FR-CLI-03): A genuine bug raises through the entry point and
  prints a traceback; only handled failures are structured. Status:
  Accepted as current behavior.

### Gaps

- **GAP-001** (User Story 3): The MCP server has no per-tool rate limiting
  or auditing beyond what the web server's access log gives. Status:
  Accepted.