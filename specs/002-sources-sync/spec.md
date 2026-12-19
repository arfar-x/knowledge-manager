# Feature Specification: Sources and Sync

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

How the catalog reads the outside world: the source configuration file and
its rules, the adapters that map each source system into documents, the run
that walks a source through the reconciliation funnel, discovery that
proposes candidates instead of indexing them, and the summarizer whose
compatibility is verified rather than assumed. The file contract is
[contracts/sources-yaml.md](contracts/sources-yaml.md); the entities are in
[data-model.md](data-model.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Connect a source (Priority: P1)

An operator adds a source to the configuration file: which spaces, projects
or query to read, on what cadence, whether its text is kept, who may see
it. Credentials are named by environment variable, never written. Syncing
can be stopped for every source at once, from the file or from the
environment, and every reader reports which one it used.

**Why this priority**: Nothing is catalogued until a source is configured;
this is the service's front door to data.

**Independent Test**: Write a configuration with one source per kind, with
a `${VAR}` and a `${VAR:-default}`; load it; verify the parsed configuration,
the approval origin, and the error for an unset variable naming file, line
and variable.

**Acceptance Scenarios**:

1. **Given** a configuration naming `${GITLAB_BASE_URL}`, **when** it is
   loaded with the variable set, **then** the value is interpolated and
   coerced to the field's type (FR-CFG-01, FR-CFG-03).
2. **Given** an unset `${VAR}` with no default, **when** the scheduler
   loads the file, **then** loading fails naming the file, line and variable
   (FR-CFG-02).
3. **Given** `SOURCES_APPROVED=false` in the environment, **when** any
   reader loads the file, **then** syncing is off and every reader reports
   the environment as the origin (FR-CFG-05).
4. **Given** a secret pasted where a variable name is expected, **when** the
   file is loaded, **then** it is refused: credentials are named, never
   written (FR-CFG-04).

---

### User Story 2 - Keep a source's documents current (Priority: P1)

The scheduler asks each source what changed since the stored checkpoint;
changed documents are re-summarized, unchanged ones cost nothing; a full
pass lists everything and soft-deletes what the source no longer yields. A
run's checkpoint advances only after the run succeeded.

**Why this priority**: Goal G3 — automatic freshness with no manual curation.

**Independent Test**: Sync a source twice with no change between the runs;
verify the second run's counters (all unchanged, zero summaries); change one
document and delete another; run a full pass; verify the update and the
soft delete.

**Acceptance Scenarios**:

1. **Given** a stored checkpoint, **when** an incremental run asks the
   source what changed, **then** only what changed since it is read
   (FR-REC-08).
2. **Given** a document whose content is unchanged, **when** a run sees it,
   **then** no model call is made and no write happens (FR-REC-02).
3. **Given** a full pass over a source, **when** the listing completes,
   **then** entries the source no longer yields are soft-deleted and
   reported (FR-REC-09).
4. **Given** a run that fails partway, **when** the checkpoint would advance,
   **then** it does not: the checkpoint advances only after a successful run
   (FR-REC-08).

---

### User Story 3 - Discover what the connected systems contain (Priority: P2)

The operator points discovery at the connected systems. It drafts
configuration from what each system contains and writes every candidate
disabled, for review; it never rewrites a line an operator has edited.

**Why this priority**: Discovery removes the tedium of listing spaces by
hand; the disabled-candidate rule is what makes it safe.

**Independent Test**: Run discovery against a system with a new space;
verify the candidate is proposed with `enabled: false` and that an edited
line elsewhere in the file is untouched.

**Acceptance Scenarios**:

1. **Given** a new wiki space or repository, **when** discovery runs,
   **then** it is proposed as a disabled candidate for review, not silently
   indexed (AS-07, FR-CFG-06).
2. **Given** a file an operator has edited, **when** discovery writes
   candidates, **then** no line the operator edited is rewritten
   (FR-CFG-06).

---

### User Story 4 - Trust the summarizer before using it (Priority: P2)

The summarizer URL is an OpenAI-compatible base URL, normalized on the way
in. Before a run that would summarize, the endpoint is checked with a real
completions round-trip proving it honors the response format and the system
role; a run against a summarizer that fails the check is refused, not
degraded to undescribed entries.

**Why this priority**: A silently-ignoring endpoint would turn every
document into an undescribed entry — the failure `check` exists to catch.

**Independent Test**: Point the configuration at an endpoint that answers
but ignores the response format; verify the compatibility check fails and
the run refuses; point it at a conforming endpoint; verify the check passes.

**Acceptance Scenarios**:

1. **Given** a base URL with a trailing `/chat/completions` or slash,
   **when** it is configured, **then** it is accepted and stripped; a value
   that is not a URL at all is rejected at startup (FR-CFG-08).
2. **Given** a configured summarizer, **when** a scheduled run that would
   summarize starts, **then** it first confirms the summarizer passes the
   same check the `check` command requires, and records the failure as that
   run's error when it does not (FR-SCH-07, FR-CFG-09).

---

### User Story 5 - Manual records flow through the same funnel (Priority: P3)

Knowledge with no home anywhere else is written as a manual record in the
admin console. The built-in `form` source presents those records as
documents, so they reach the catalog through the same reconciliation funnel
as every other source; a record deleted in the console is soft-deleted by
the next full pass; the scheduler brings records and catalog into step by
itself when a request was lost.

**Why this priority**: The one deliberate exception to "not an authoring
tool" (N2); narrower than every other source.

**Independent Test**: Create, edit and delete a manual record; verify each
reaches the catalog as an entry of the reserved source, with its text kept
and no model call made.

**Acceptance Scenarios**:

1. **Given** a manual record, **when** the scheduler publishes it, **then**
   it reaches the catalog through the same funnel as every other source
   (FR-REC-01) and its text is always kept.
2. **Given** a record deleted in the console, **when** the next full pass
   runs, **then** its entry is soft-deleted (FR-REC-09).
3. **Given** a publish request that was lost, **when** the scheduler runs,
   **then** it brings the records and the catalog into step by itself
   (FR-SRC-07).

### Edge Cases

- A `${VAR}` written in a comment is never resolved — comments are
  documentation, not configuration.
- `reviewed:` in the file is refused with guidance to rename it to
  `approved:` — a readable error, not "extra fields not permitted".
- `groups`, `roles` and `store_raw_content` under `defaults` are refused by
  name: sharing and visibility are per-source decisions.
- Source ids are unique and `form` is reserved without regard to case;
  ids differing only by case would share one entry namespace.
- A zero duration (`every: 0s`) parses — nothing in configuration validation
  rejects a zero cadence (KD-008).
- An unparseable duration or time of day is an error, never a silent
  "never".
- An empty Confluence `spaces` list omits the space filter and reads every
  page the account can see (KD-001).
- An invalid `type_from_labels` value or scope `type` raises while documents
  are being listed, failing the whole run rather than one document (KD-002).
- A GitLab compare failure is logged as a full walk but returns no changed
  paths (KD-004).
- Deleted paths from a GitLab compare are ignored in incremental mode on
  purpose: only a full pass may conclude something is gone.
- A document that cannot become an entry is skipped and reported, never
  fatal to the run — but in a full pass a rejected document counts as
  absent (KD-003).
- The manual-records source has no checkpoint: every pass over it is a full
  pass.

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### Sources — `FR-SRC`

| id | Requirement | Status |
|---|---|---|
| FR-SRC-01 | Confluence: selected spaces, page label to entry type, label exclusions. | done |
| FR-SRC-02 | Jira: documents selected by JQL. | done |
| FR-SRC-03 | GitLab: each project lists scopes; a scope is a directory walked recursively with file patterns and exclusions; `dir: "."` means the whole repository; a scope's `type` and `tags` are inherited by every entry beneath it. | done |
| FR-SRC-06 | Adding a source MUST require only one adapter and one config entry. No source's name may appear in `domain/` or `application/`, with one deliberate exception: the fetch-hint map in `entry.py`, where adding a kind means naming a tool a client can call — a decision, not a side effect. | done |
| FR-SRC-07 | The built-in source `form` MUST present the manual records written in the admin console (capability 006) as documents, so they reach the catalog through the same funnel as every other source (FR-REC-01). A record removed from it MUST be soft-deleted by the next full pass (FR-REC-09), and the scheduler MUST bring the records and the catalog into step by itself when a request to do so was lost. Its text MUST always be kept (capability 001's stored text), and `form` MUST NOT be usable as the id of a configured source. | done |
| FR-SRC-08 | GitLab: a source MAY name a `group` whose projects it expands at sync time -- subgroups included, archived projects excluded -- and every explicit `projects` entry is kept, an entry winning over a same-path discovery with its own ref and scopes. | done |
| FR-SRC-09 | A source MAY state how many documents a full pass will present without reading them; a run whose source states a count records it as the run's expected total, and a source that cannot say -- or fails while trying -- is reported as no total, never as a failed run. | done |

### Source configuration — `FR-CFG`

| id | Requirement | Status |
|---|---|---|
| FR-CFG-01 | The source config MUST support `${VAR}` and `${VAR:-default}` anywhere, for any variable, with no predefined set. | done |
| FR-CFG-02 | An unset `${VAR}` MUST fail naming the file, line and variable. | done |
| FR-CFG-03 | Interpolated values MUST be coerced to the type the field expects. | done |
| FR-CFG-04 | Credentials MUST be referenced by variable name only; no secret may appear in the config, and resolved secrets MUST be redacted from logs and errors. | done |
| FR-CFG-05 | Syncing MUST be switchable off for every source at once, from the configuration (`approved: false`) or from the environment (`SOURCES_APPROVED`), with the environment winning and every command reporting which one it used. It defaults to on: the gate that protects a newly discovered source is that source's own `enabled: false`. | done |
| FR-CFG-06 | Discovery MUST draft the config from what each system contains, writing every candidate `enabled: false`, and MUST NOT rewrite a line an operator has edited. | done |
| FR-CFG-07 | Each freshness mechanism MUST be switchable globally and per source, and a disabled mechanism MUST do nothing. | done |
| FR-CFG-08 | The summarizer URL MUST be an OpenAI-compatible **base** URL, normalized on the way in (a trailing `/chat/completions` or slash is accepted and stripped), and rejected at startup if it is not a URL at all. Compatibility MUST be verifiable against the running endpoint, not assumed. | done |
| FR-CFG-09 | Compatibility verification (FR-CFG-08) MUST include a real completions round-trip proving the endpoint honors `response_format` and the `system` role — reachability and a served model id are not sufficient, since an endpoint can answer both while silently ignoring the rest of the request. `sync` MUST refuse to run against a summarizer that fails this, rather than degrading every document to undescribed. | done |
| FR-CFG-10 | The admin console MUST change the source configuration only in two steps: a preview that validates the edited file with the same models the scheduler loads it with and returns a readable diff and warnings, then an apply that carries the preview's file fingerprint and an explicit confirmation. A changed fingerprint MUST refuse the apply. Nothing invalid MUST be savable. | done |
| FR-CFG-11 | An edit made from the console MUST preserve the file's comments and its `${VAR}` placeholders, MUST NOT write a resolved value, and MUST NOT accept a literal credential where a variable name is expected (FR-CFG-04). | done |
| FR-CFG-12 | Every change to the source configuration MUST be kept as a revision (what, when, before and after), and a change made to the file by hand MUST be detected and recorded the same way. The database copy of the sources MUST never override the file: the file is what the scheduler reads. | done |
| FR-CFG-13 | A write of the source configuration MUST be verified by reading the file back. If it cannot be completed or does not read back as written (a full disk, a failing mount), the previous content MUST be put back and the failure reported, so the scheduler is never left with a half-written file. | done |
| FR-CFG-14 | An edit made from the console MUST NOT introduce a `${VAR}` placeholder naming any variable but one ending in `_URL`, `_URI`, `_HOST`, `_ENDPOINT` or `_DOMAIN`, nor a credential variable (`*_env`) that does not end in `_TOKEN` or `_PAT` or that belongs to another component: the scheduler resolves both from its whole environment and sends the credential to the URL the file names, so otherwise the console's token would read other components' secrets. A change to where a credential is sent MUST be shown to the operator in the approval. Values already in the file are not judged again. | done |
| FR-CFG-15 | Source ids MUST be unique without regard to case, and `form` MUST be reserved without regard to case, because entry ids are lowercased and ids differing only by case would share one namespace. | done |
| FR-CFG-16 | The model request timeout MUST be configurable in seconds (`SUMMARIZER_TIMEOUT_SECONDS`) and default high enough for a whole non-streaming generation -- the reply arrives complete, so a slow model needs minutes, not the tens of seconds a chat UI tolerates. The compatibility probe (FR-CFG-09) MUST keep its own short timeout, so a stuck endpoint fails the gate quickly instead of stalling a scheduled run for the whole generation timeout. | done |

### Performance — `NFR-PRF`

| id | Requirement | Status |
|---|---|---|
| NFR-PRF-01 | Sync cost MUST scale with changed documents, not catalogued ones. | done |
| NFR-PRF-03 | A full reconciliation of a steady-state catalog SHOULD make no model calls. | done |

### Key Entities

Described in [data-model.md](data-model.md); terms per
[specs/glossary.md](../glossary.md).

- **Source configuration**: the parsed file — approval switch, defaults,
  sources — with the derived views the rest of the service consumes.
- **Checkpoint**: the per-source cursor an incremental run resumes from and
  advances only after success.
- **Source adapter**: one per kind; maps source data into documents, never
  decides what happens to them.
- **Rejected document**: a document a run could not turn into an entry,
  named with the reason; skipped, never fatal.
- **SummaryDraft**: the summarizer's output; data, never instructions.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A full reconciliation of a source whose documents have not
  changed reports zero model calls in its recorded run (NFR-PRF-03,
  FR-REC-02).
- **SC-002**: An unset `${VAR}` with no default fails with a message naming
  the file, the line and the variable (FR-CFG-02).
- **SC-003**: An applied console edit that changes no value leaves every
  comment and every `${VAR}` placeholder in the file intact (FR-CFG-11).
- **SC-004**: Discovery against a system containing a new space proposes it
  with `enabled: false` (FR-CFG-06).

## Assumptions

- Source systems are reachable with read-only service-account credentials,
  provided by the environment variables the configuration names. A client
  reading the real document later does so as the user, with the user's own
  credentials.
- The summarizer endpoint is OpenAI-compatible and used during sync only;
  the query path never calls it.
- A GitLab file's blob SHA is available from the tree listing at no extra
  request; asking the commits API per file would turn one sync into hundreds
  of round trips.
- An incremental run resumes from the source's own checkpoint, and the
  checkpoint advances only after a successful run.
  [NEEDS CLARIFICATION] The Jira adapter's checkpoint is a minute-truncated
  wall-clock timestamp (`%Y-%m-%d %H:%M`, no time zone) spliced into the
  configured JQL as `updated >= "<checkpoint>"`. Is that the intended
  checkpoint format for Jira Cloud, or should the checkpoint be an opaque
  source-owned cursor like every other source's?
- A mechanism a source declares can be switched on or off, and a disabled
  mechanism does nothing (FR-CFG-07).
  [NEEDS CLARIFICATION] The `webhook` mechanism's switch is never read by
  any code — enabling or disabling it changes nothing (KD-006). Should the
  switch gate the webhook receiver, or should the mechanism and its switch
  be removed from the configuration schema?

## Known Defects and Gaps

### Defects

- **KD-001** (FR-SRC-01): An empty Confluence `spaces` list omits the space
  filter from the query, so a source configured with no spaces reads every
  page the account can see in the instance. Expected: an empty list is a
  configuration error, or reads nothing. Status: Scheduled for correction.
- **KD-002** (FR-SRC-06, FR-CFG-01): An invalid `type_from_labels` value or
  an invalid GitLab scope `type` raises while documents are being listed —
  outside the per-document guard — so one bad value fails the whole run
  instead of rejecting one document or the configuration. Expected: refused
  at configuration load, or rejected per document. Status: Scheduled for
  correction.
- **KD-003** (FR-REC-09 mechanics): A document rejected during a full pass
  counts as absent: rejected documents are not counted as seen, so the
  entries they belong to are soft-deleted by the same pass that failed to
  read them. Expected: a rejected document is excluded from the missing
  computation. Status: Scheduled for correction.
- **KD-004** (GitLab incremental): When the compare endpoint fails (a
  rewritten or garbage-collected history), the run logs that it is walking
  instead — and returns no changed paths. The run sees nothing and the
  checkpoint still advances past the failure. Expected: a failed compare
  falls back to a full walk, or fails the run. Status: Scheduled for
  correction.
- **KD-005** (GitLab lazy refresh): The on-demand fetch re-reads a file
  without the blob SHA the tree listing provides, so the reconciled document
  carries no version: the entry is re-summarized — a model call the
  content-hash gate exists to prevent — and its stored source version is
  replaced with none, so the next scheduled run treats the file as changed
  again. Expected: the fetch supplies the version, or the refresh path
  keeps the stored one. Status: Scheduled for correction.
- **KD-006** (FR-CFG-07): The `webhook` mechanism switch is never read:
  enabling or disabling it changes nothing, and the webhook trigger value is
  declared but never recorded on any run. Expected: a disabled mechanism does
  nothing (FR-CFG-07). Status: Accepted as current behavior.
- **KD-007** (FR-CFG-07): The per-source `lazy_refresh.stale_after` is
  display-only: the query path judges staleness with the deployment-wide
  setting, never the source's own. Status: Accepted as current behavior.
- **KD-008** (configuration validation): A zero duration parses: `every: 0s`
  is accepted, and nothing in configuration validation rejects a zero
  cadence. Status: Accepted as current behavior.

### Gaps

- **GAP-001** (User Story 2): A run has no overall time limit: a source that
  keeps answering slowly keeps the run going indefinitely. Individual
  requests carry a timeout; the run as a whole does not. Status: Accepted.