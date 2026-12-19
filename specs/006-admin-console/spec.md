# Feature Specification: Admin Console

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

The operator's door: a Starlette API and a React single-page app, as its own
service off its own compose profile. It reads everything and writes only its
own tables — its database role cannot touch the catalog, and a test proves
it. Anything that changes entries is a request row the scheduler carries
out. The HTTP surface is [contracts/routes.md](contracts/routes.md); the
console's entities are in [data-model.md](data-model.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - See whether the catalog is healthy (Priority: P1)

The operator opens the console and sees the overview: what `status` reports,
whether the scheduler is alive, whether syncing is approved and where that
came from, what is queued, and how the last day's runs went. The runs view
lists them by source, status and mode; each reads in full. The schedule view
shows every source and mechanism — cadence, last run, next due — with a
disabled mechanism shown as disabled, not omitted.

**Why this priority**: The console's first job is visibility; everything it
can do, it can only do because it can see first.

**Independent Test**: With runs, requests and gaps recorded, load the
overview, runs and schedules views; verify each field against the database.

**Acceptance Scenarios**:

1. **Given** recorded runs and a live scheduler, **when** the overview
   loads, **then** it reports the `status` fields, scheduler aliveness,
   approval and origin, the queue, and the last day's runs (FR-ADM-05).
2. **Given** runs across sources and modes, **when** they are listed,
   **then** the list filters by source, status and mode, newest first and
   paged, and each run reads in full (FR-ADM-06).
3. **Given** every source and mechanism, **when** the schedule view loads,
   **then** each shows its cadence, last run and next due, disabled ones
   shown as disabled (FR-ADM-07).
4. **Given** a source whose most recent run failed, and a source whose
   failed run a later successful run superseded, **when** the overview
   loads, **then** the first degrades the verdict and the second does not
   (FR-ADM-25).

---

### User Story 2 - Ask the scheduler to do the writing (Priority: P1)

The console cannot write the catalog — its role cannot, and a test proves
it. So an operator's ask becomes a request row: a sync of one source or of
every enabled source, incremental or full, dry run, forced; a purge of a
source's kept text, with the warning that the next sync restores it; the
retirement of a source no longer configured. Requests return at once, are
cancellable until they start, and their progress and result are read from
the run they produce.

**Why this priority**: This is the only write path from the console, and
the rule that keeps it safe (constitution V).

**Independent Test**: Request a sync and cancel it before it starts; request
another and let it run; verify the queue, the cancellation, and the run the
request produced. Request a purge for `form`; verify the refusal.

**Acceptance Scenarios**:

1. **Given** the console's database role, **when** it attempts any catalog
   write, **then** the role cannot: it reads everything and writes only the
   console's own tables (FR-ADM-04).
2. **Given** an operator's sync request, **when** it is queued, **then** it
   returns at once, is cancellable until it starts, and its progress comes
   from the run it produces (FR-ADM-08).
3. **Given** a purge request, **when** it is queued, **then** the operator
   was warned the next sync restores the text while the source keeps it
   (FR-ADM-09).
4. **Given** a source no longer configured, **when** its entries are
   retired, **then** they stop appearing in search — reported, not erased,
   and back if the source returns — and their stored text is removed
   (FR-ADM-16). Deleting the source from the console says its entries
   otherwise stay searchable, and offers to retire them.

---

### User Story 3 - Author and manage manual records (Priority: P2)

The operator writes knowledge that lives nowhere else: a record with a title
and summary per configured language, a body, a type, tags, keywords and an
owner. Saving queues the sync that publishes it; the record's text is
readable by every catalog user, and the operator is told so. A summary can
be drafted on demand — a draft until saved, and a stored draft reaches the
entry without another model call. The record is readable the way an agent
reads it: in pages with the same offsets and totals as `kb_get`.

**Why this priority**: The one deliberate exception to "not an authoring
tool"; the catalog's only authored words.

**Independent Test**: Create a record, draft its summary, save, verify the
entry appears with the approved summary and no model call at publish time;
read its text through the console's paged view; delete it and verify the
entry is soft-deleted by the next full pass.

**Acceptance Scenarios**:

1. **Given** a saved record, **when** the publish sync runs, **then** its
   entry appears with the operator-approved summary and no model call
   (FR-ADM-13).
2. **Given** a draft summary, **when** the operator saves it, **then** the
   entry updates without another model call; saving only the summary still
   updates the entry (FR-ADM-13).
3. **Given** a record's stored text, **when** it is read in the console,
   **then** the pages carry the same offsets and totals as `kb_get`
   (FR-ADM-14).
4. **Given** a record saved by someone else since the editor opened it,
   **when** the operator saves, **then** the save is refused saying so, not
   an overwrite (FR-ADM-19).
5. **Given** the record editor, **when** it renders, **then** the summary in
   every configured language sits directly under the draft control, and a
   published record shows the summary the catalog currently serves
   (FR-ADM-21).

---

### User Story 4 - Change the source configuration safely (Priority: P2)

The operator edits sources through the two-step flow: a preview that
validates the edited file with the scheduler's own models and returns a
readable diff and warnings, then an apply carrying the preview's fingerprint
and explicit confirmation. Comments and `${VAR}` placeholders survive; no
resolved value is ever written; a changed fingerprint refuses the apply.
Every change — console or hand — is kept as a revision.

**Why this priority**: `sources.yaml` is the only truth; the console edits
it without being able to corrupt it.

**Independent Test**: Edit a source through preview and apply; verify the
diff, the surviving comments and placeholders, the revision row, and that an
apply with a stale fingerprint is refused.

**Acceptance Scenarios**:

1. **Given** an edited file, **when** it is previewed, **then** it is
   validated with the scheduler's models and a diff and warnings return
   (FR-ADM-11, FR-CFG-10).
2. **Given** a preview, **when** the apply carries a stale fingerprint,
   **then** the apply is refused (FR-CFG-10).
3. **Given** turning kept text on, **when** the operator confirms, **then**
   they were warned every catalog user can then read that text (FR-ADM-11).
4. **Given** any change to the file, **when** it is recorded, **then** a
   revision exists with what, when, before and after — hand edits included
   (FR-CFG-12).

---

### User Story 5 - See what needs attention, without secrets (Priority: P2)

The console lists what needs attention: failed and warning runs with the
documents they rejected, failed refreshes, and the gap log. It shows what
the scheduler sees where only the scheduler can see it — whether syncing is
switched off by its environment, and a configuration error that stops it.
No response contains the value of an environment variable, a token or a
password; a credential is reported only as set or not set, learned from the
scheduler's heartbeat.

**Why this priority**: The console is where the operator triages; the
no-secrets rule is what makes it safe to hand around.

**Independent Test**: Record a failed run with rejected documents and a
failed refresh; load the issues view; verify both appear. Inspect every
response for credential values; verify none.

**Acceptance Scenarios**:

1. **Given** failed runs and failed refreshes, **when** the issues view
   loads, **then** they appear with the documents each run rejected
   (FR-ADM-10).
2. **Given** the gap log, **when** it is read, **then** it shows what people
   searched for and did not find (FR-ADM-10).
3. **Given** a configuration error that stops the scheduler, **when** the
   console reads the heartbeat, **then** it shows the error — and nothing
   the console reads from its own environment reaches a response through a
   `${VAR}` in the file (FR-ADM-20).
4. **Given** any endpoint, **when** its response is inspected, **then** no
   environment value, token or password appears; credentials are set/not-set
   only (FR-ADM-15).

### Edge Cases

- Without a valid session every endpoint but the health check answers 401;
  the admin token is at least 32 characters and compared in constant time
  (FR-ADM-01).
- A change request without the console's own header, or with a mismatching
  `Origin`, is refused 403 (FR-ADM-03).
- A request body over its bound is refused 413 without being read in full
  (FR-ADM-18).
- The health check fails when the database cannot be reached (FR-ADM-17).
- A purge or retire request targeting `form` is refused by the console —
  manual records are always kept readable and are retired one by one; the
  guard lives in the console, not in the request queue or the scheduler
  (KD-001).
- Repeated failed logins are slowed down (FR-ADM-02).
- The record editor's body bound is the size the catalog keeps, so what an
  operator saves is what agents read (FR-ADM-18).

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### Admin console — `FR-ADM`

| id | Requirement | Status |
|---|---|---|
| FR-ADM-01 | The console MUST refuse to start without an admin token of at least 32 characters, and MUST compare tokens in constant time. Without a valid session or the token, every endpoint but the health check MUST answer 401. | done |
| FR-ADM-02 | Login MUST issue a signed, `HttpOnly`, `SameSite=Strict` session cookie that stops working when the token changes. Repeated failed logins MUST be slowed down. | done |
| FR-ADM-03 | A request that changes anything MUST carry the console's own header and, when the browser sends an `Origin`, one that matches the console; otherwise it MUST be refused with 403. | done |
| FR-ADM-04 | The console MUST NOT write the catalog (entries, kept text, overrides, checkpoints). Its database role MUST be able to read everything, write only the console's own tables, and append to `search_miss` -- a console miss is a gap signal exactly like a tool's, the gaps list is incomplete without it, and a failed miss log must not turn a search's honest "nothing matched" answer into an error. Appending means INSERT and nothing else. | done |
| FR-ADM-05 | The overview MUST report what `status` reports (FR-CLI-04) and, besides, whether the scheduler is alive (FR-SCH-12), whether syncing is approved and where that came from (FR-CFG-05), what is queued, and how the last day's runs went. | done |
| FR-ADM-06 | Runs MUST be listable by source, status and mode, newest first and paged, and each run MUST be readable in full (FR-SCH-09). | done |
| FR-ADM-07 | The schedule view MUST list, for every source and mechanism, its cadence, its last run and its next due time (FR-SCH-13), and MUST show a disabled mechanism as disabled rather than omit it. | done |
| FR-ADM-08 | An operator MUST be able to request a sync of one source or of every enabled source, as incremental or full, as a dry run, and forced (FR-REC-12), and to cancel a request that has not started or is running: a running request's cancellation stops its work and is recorded as a cancelled run, not a failed one. The request MUST return at once; its progress and result are read from the run it produces. | done |
| FR-ADM-09 | An operator MUST be able to request that a source's kept text be purged (FR-CNT-05). The request MUST warn that the next sync restores it while the source still keeps text. | done |
| FR-ADM-10 | The console MUST list what needs attention: failed and warning runs with the documents they rejected, failed refreshes, and the gap log (FR-SRCH-07): what people searched for and did not find. | done |
| FR-ADM-11 | An operator MUST be able to create, edit and delete sources through the two-step flow of FR-CFG-10, including a source's mechanisms, its kept-text setting and the global approval switch. Turning kept text on MUST warn that every catalog user can then read that text (C6). | done |
| FR-ADM-12 | An operator MUST be able to create, edit and delete manual records for the `form` source, each with a title and a summary per configured language, a body, a type, tags, keywords and an owner, and MUST be told the record's text is readable by every catalog user. Saving MUST queue the sync that publishes it. | done |
| FR-ADM-13 | An operator MUST be able to ask for a summary of a record's content on demand. The result MUST be a draft: nothing is stored until the operator saves it, and a stored draft MUST reach the entry without another model call. Saving only the summary MUST still update the entry. | done |
| FR-ADM-14 | An operator MUST be able to read a stored record the way an agent does: in pages with the same offsets and totals as `kb_get` (FR-CNT-08). | done |
| FR-ADM-16 | An operator MUST be able to retire the entries of a source that is no longer configured, so they stop appearing in search. Retiring is the soft delete of FR-REC-05 -- the entries are reported, not erased, and come back if the source returns -- and removes their stored text (FR-CNT-06). Deleting a source from the console MUST say that its entries otherwise stay searchable, and offer to retire them. | done |
| FR-ADM-15 | No response MUST contain the value of an environment variable, a token or a password; a credential is reported only as set or not set. | done |
| FR-ADM-17 | The console's health check MUST fail when the database cannot be reached, so a console holding a dead connection is not reported healthy. | done |
| FR-ADM-18 | A request body MUST be bounded: 1 MiB for every endpoint except saving a record, and for that the size the catalog keeps plus room for the JSON around it; a larger one MUST be refused (413) without being read in full. A record's text MUST NOT exceed the size the catalog keeps (capability 001's stored-text cap), so what an operator saves is what agents read. | done |
| FR-ADM-19 | Saving a record that was saved by someone else since the editor opened it MUST be refused, saying so, rather than overwrite it. | done |
| FR-ADM-20 | The console MUST show what the scheduler sees where only the scheduler can see it: whether syncing is switched off by its environment, and a configuration error that stops it. Nothing the console reads from its own environment may reach a response through a `${VAR}` in the file. | done |
| FR-ADM-21 | The record editor MUST show an operator a record's summary, in every configured language, together with the control that drafts one on demand -- the summary to write or correct by hand sits directly under that control, not elsewhere in the form -- and, for a record that is published, MUST show the summary the catalog currently serves (and none for a record not yet published) so what agents are told can be compared with what is about to be saved. | done |
| FR-ADM-22 | An operator MUST be able to edit a source's relation vocabulary -- its relation kinds and entity types -- through the same two-step flow as every other source setting, and a vocabulary name the domain refuses MUST be rejected at preview, never at the next sync (FR-REL-02). | done |
| FR-ADM-23 | A run's detail MUST show the log lines the run recorded about itself -- start, per-document progress, rejections, failure and completion -- and, while a run is in progress, how far it has got and how much is left against the last known total for that source -- the run's own expected total when the source stated one up front, otherwise the last completed full run's seen count -- drawn as a progress bar whenever a total is known; reading them MUST NOT require the scheduler's logs, and a run that recorded none shows an empty state. | done |
| FR-ADM-24 | The console's search page MUST take a single phrase or term -- no argument form, no filters -- and on submit MUST show what each phrase-applicable model-facing tool returns for it: `kb_search` (the phrase serving as both the user's words and the catalog query), `kb_entity`, `kb_impact` and `kb_trace`. Each tool's own payload MUST be shown as returned -- ranked hits carrying the `fetch` hint and the stale flag, the resolved entity hub, the impact walk, the trace chain -- structured not-found and bad-argument answers included, so an operator can inspect exactly what data an agent is handed for a phrase and optimize the tools and the catalog's knowledge against it. The console's tool calls run with the operator's scope, like every other catalog read here (FR-GRV-03). | done |
| FR-ADM-25 | The overview's health verdict (FR-ADM-05) MUST count only unresolved failures: a failed run degrades the system only while it is still the most recent run of its source and started within the last 24 hours; a later run of the same source that ended in success or warning MUST resolve it. The problems list MUST name the sources whose most recent run failed. | done |
| FR-ADM-26 | The reports list MUST show an in-progress run's progress as a bar whenever its total is known -- the run's own expected total, otherwise the last completed full run's seen count -- and a request the scheduler is serving MUST show the progress of the run it carries; a row with no known total shows no bar. | done |
| FR-ADM-27 | The issues view MUST state whether the failures it lists are open or historical: when the health verdict (FR-ADM-25) counts no unresolved failure, it MUST say the listed runs are historical records that a later run superseded or that aged out of the verdict's window; when the verdict names problems, it MUST show them at the top of the list. | done |
| FR-ADM-28 | The source editor MUST be able to set and clear a GitLab source's group (FR-SRC-08), and MUST point out when a GitLab source names neither a group nor a project -- such a source syncs nothing. | done |
| FR-ADM-29 | The overview MUST state the verdict's latest situation in detail: when the verdict counts no open failure but runs failed in the last 24 hours, it MUST say those failures were superseded or aged out instead of showing an unqualified all-clear; and when the summarizer verdict is failing, it MUST show the error the scheduler reported. | done |

### Key Entities

Described in [data-model.md](data-model.md); terms per
[specs/glossary.md](../glossary.md).

- **Manual record**: the authored words of the `form` source, with the
  operator-approved summary and the revision that doubles as the concurrency
  token.
- **Session**: the shared-token or SSO cookie that admits an operator.
- **Source change**: the preview/apply payload of the two-step edit.
- **Revision record**: the configuration's history, console or hand.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The console's database role provably cannot write any catalog
  table (FR-ADM-04) — a test asserts the grants.
- **SC-002**: No response from any endpoint contains a credential value;
  credentials appear only as set/not-set (FR-ADM-15).
- **SC-003**: An apply with a fingerprint that no longer matches the file is
  refused, and nothing invalid is savable (FR-CFG-10, FR-ADM-11).
- **SC-004**: Every write the console causes is visible as a request row the
  scheduler carried out, with the run it produced (FR-ADM-04, FR-SCH-11).

## Assumptions

- The console runs as its own service, off unless its compose profile is
  enabled, published only on loopback by default (NFR-DEP-08, capability
  008).
- The scheduler is the one place that carries requests out; the console
  holds no source credentials and no response may contain one (FR-ADM-15).
- `config/sources.yaml` stays the only truth; the console edits it through
  the preview/apply flow, keeping comments and placeholders.

## Known Defects and Gaps

### Defects

- **KD-001** (FR-ADM-04, FR-ADM-09, FR-ADM-16): The guard that refuses a
  purge or retire of the built-in `form` source lives in the console's
  handlers only. The request queue accepts such a request from any caller
  with write access to `sync_request`, and the scheduler executes any queued
  row without re-checking — so a row written around the console (a direct
  database write, a future action that forgets the guard) purges or retires
  the manual records. Expected: the guard belongs in the request queue or
  the scheduler, where every path passes. Status: Scheduled for correction.

### Gaps

- **GAP-001** (User Story 2): A `failed` request is terminal — the console
  shows it but offers no retry; the operator must queue a new one
  (capability 004, KD-006 there). Status: Accepted.
- **GAP-002** (User Story 1): The overview's "last day's runs" and the
  issues view read the run history as it is; nothing prunes or archives old
  runs (capability 007's gap). Status: Accepted.