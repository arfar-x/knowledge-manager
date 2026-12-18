# Feature Specification: Scheduling

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

The scheduler is the service's only long-lived writer. It decides what is due
— a pure function of the configuration, the last run times and the clock —
and does it: cadenced syncs per source, the nightly full pass, the lazy
refresh drain, requests queued from outside (the console), manual-record
publication, and a heartbeat every tick. Failures are recorded, never raised
at loop boundaries.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Everything runs on its own cadence (Priority: P1)

With the service up, each enabled source syncs incrementally on its cadence
(`every: 15m`), gets its full pass at its time of day (`at: "03:00"`, in the
deployment's timezone), and the lazy refresh drain works through what readers
have queued. A disabled mechanism produces no job at all; a source already
running produces none either, however slow that run is.

**Why this priority**: Goal G3 — freshness with no human in the loop; the
cadence rules are the scheduler's whole job.

**Independent Test**: Feed the due-decision function a configuration, last
run times and a fixed clock; assert which jobs are due for each cadence,
with no sleeping and no database.

**Acceptance Scenarios**:

1. **Given** a configuration with mixed switches, **when** the decision runs,
   **then** each mechanism runs at its configured cadence per source and a
   disabled one produces no job at all (FR-SCH-01).
2. **Given** the configuration, last run times and the current time, **when**
   what is due is computed, **then** the answer is a pure function of exactly
   those inputs (FR-SCH-02).
3. **Given** a source whose previous run is still going, **when** its cadence
   comes round again, **then** no second run starts (FR-SCH-05).
4. **Given** `at: "03:00"` and a non-UTC `TIMEZONE`, **when** the nightly
   job is due, **then** it is due at 03:00 in that zone; an unknown zone
   name fails at startup naming the value (FR-SCH-06).

---

### User Story 2 - A failed source does not stop the others (Priority: P1)

One source's run fails — the system is down, the credentials expired. The
failure is recorded on that source's run; the other sources and the scheduler
carry on; the next cadence is attempted as scheduled.

**Why this priority**: A scheduler where one bad source stops everything is
a scheduler that takes the whole catalog down with one outage.

**Independent Test**: Configure one source whose adapter raises; run ticks;
verify the failing source's run is recorded with its error and the other
sources' runs proceed.

**Acceptance Scenarios**:

1. **Given** a source whose run raises, **when** the tick processes it,
   **then** the other sources and the scheduler are unaffected, the failure
   is recorded, and the next cadence is attempted (FR-SCH-03).
2. **Given** any run, **when** it starts and ends, **then** it is recorded
   with its counts, duration and error — `running` at start, then `success`,
   `warning` (documents were rejected) or `error` (FR-SCH-08) — so "is this
   thing still working" is answerable after the fact (FR-SCH-04).
3. **Given** a run record, **when** it is read, **then** it says what started
   it, its mode, whether it was a dry run or forced, which documents were
   rejected and why, how many texts were stored and purged, and the
   checkpoint it ended on (FR-SCH-09).
4. **Given** a source whose run was cancelled partway or closed as
   interrupted at a restart, **when** the next cadence comes round, **then**
   it runs from the same checkpoint and completes the work left undone; the
   unfinished run blocks nothing (FR-SCH-14).

---

### User Story 3 - Restarts lose nothing and duplicate nothing (Priority: P1)

The scheduler restarts. It closes any run still marked `running` as
`interrupted` — not a failure, the process was simply gone — and seeds each
cadence's last-run time from the recorded runs, so a restart does not make
every source due at once, nor make a nightly job wait another day.

**Why this priority**: Restarts are routine (deploys, crashes); both failure
modes here are silent catalog staleness.

**Independent Test**: Record runs with varied last-run times, restart, and
assert the seeded state and the closed interrupted run.

**Acceptance Scenarios**:

1. **Given** a run still `running` when the scheduler starts, **when**
   startup completes, **then** it is closed as `interrupted` (FR-SCH-08).
2. **Given** recorded runs, **when** the scheduler starts, **then** each
   cadence's last-run time is seeded from them (FR-SCH-10).

---

### User Story 4 - Outside requests execute through the scheduler (Priority: P1)

The console cannot write the catalog (constitution V), so what it does is
queue: a sync, a purge of a source's stored text, or the retirement of a
source's entries. The scheduler executes one queued request at a time, never
alongside another run of the same source, records the run each produced, and
closes the request `done`, `failed` or `cancelled` with the run ids. A
request is cancellable until it starts and while it runs: a cancellation of
a running request stops its work and is recorded as a cancelled run, not a
failed one. The scheduler also brings manual records and the catalog into
step by itself when a publish request was lost.

**Why this priority**: This is the only write path from the console, and the
rule that keeps it safe (constitution V).

**Independent Test**: Queue a sync request for a source with a run in
progress; assert the request waits; cancel it before it starts; assert the
cancellation. Queue a purge; assert the purge runs through the same guard and
records its run.

**Acceptance Scenarios**:

1. **Given** a queued request, **when** the scheduler serves it, **then** it
   executes one job at a time and never alongside another run of the same
   source, and records the run it produced (FR-SCH-11).
2. **Given** a queued request that has not started, **when** it is
   cancelled, **then** it does not execute (FR-SCH-11).
3. **Given** a request whose run is in progress, **when** it is cancelled,
   **then** the run stops and is recorded `cancelled`, the targets not yet
   started are skipped, and the request ends `cancelled` (FR-SCH-11).
4. **Given** a manual record published while the scheduler was down, **when**
   the scheduler runs, **then** it brings the records and the catalog into
   step by itself (FR-SRC-07, capability 002).

---

### User Story 5 - The console can see the scheduler is alive (Priority: P2)

On every tick the scheduler publishes a heartbeat: when it last ran, whether
syncing is approved and where that came from, the summarizer's verdict, and
for each credential variable the source configuration names, whether it is
set — names and yes/no only, never a value. The console's overview reads it
(FR-ADM-05).

**Why this priority**: The console holds no source credentials (FR-ADM-15),
so what it knows about them comes from here.

**Independent Test**: Run ticks with a configuration naming credentials;
assert the heartbeat's fields — including that no value appears anywhere in
it.

**Acceptance Scenarios**:

1. **Given** a running scheduler, **when** the heartbeat is published,
   **then** it carries the last-tick time, the approval state and origin,
   the summarizer verdict, and per-credential names with set/unset only
   (FR-SCH-12).
2. **Given** a configuration whose summarizer is configured, **when** a run
   that would summarize is due, **then** the summarizer's compatibility is
   confirmed first and the run records the failure as its error when the
   check fails; the verdict may be reused briefly so several jobs due
   together cost one probe (FR-SCH-07).

### Edge Cases

- A source running in *another process* is skipped: the scheduler asks the
  run records which sources are in progress and does not start a second run —
  a best-effort guard that fails open when the records cannot be read
  (KD-003).
- A run cut short by a crash is closed as interrupted at the next startup,
  regardless of its age (KD-003).
- The due computation and the next-due report are one function: a job
  `next_due` reports for "now" is a job `due` returns (FR-SCH-13).
- A nightly job with no recorded run counts as having run at scheduler
  start, so the first one is the next time of day rather than never.
- The lazy-refresh drain is not tied to one source: it works through whatever
  entries readers have queued.
- A `*` (all-sources) request names every enabled source plus the built-in
  manual-records source when records exist.
- A request whose target source is mid-run is not skipped silently: the
  target is reported as an error on the request.

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### Scheduler — `FR-SCH`

| id | Requirement | Status |
|---|---|---|
| FR-SCH-01 | The scheduler MUST run each mechanism at the cadence its configuration gives (`every: 15m`, `at: "03:00"`), per source, and MUST NOT run a disabled one at all. | done |
| FR-SCH-02 | Deciding what is due MUST be a pure function of the configuration, the last run times and the current time — testable without sleeping, and without a database. | done |
| FR-SCH-03 | A source whose run fails MUST NOT stop the other sources or the scheduler; the failure MUST be recorded and the next cadence attempted. | done |
| FR-SCH-04 | Every run MUST be recorded with its counts, duration and error, so "is this thing still working" is answerable after the fact. | done |
| FR-SCH-05 | A run MUST NOT start while another run for the same source is still going, however slow that one is. | done |
| FR-SCH-06 | A scheduled time of day MUST be interpreted in the deployment's own timezone (`TIMEZONE`, an IANA name, default UTC), and an unknown zone MUST fail at startup naming the value. Every timestamp MUST be timezone-aware, so everything that compares instants stays correct regardless. | done |
| FR-SCH-07 | When a summarizer is configured, a scheduled run that would summarize (an incremental or full sync, or a lazy refresh) MUST first confirm the summarizer passes the same check `sync` requires (FR-CFG-09), and MUST NOT run, recording the failure as that run's error, when it does not. The verdict MAY be reused for a short while so several jobs due together cost one probe. | done |
| FR-SCH-08 | A run MUST be recorded when it starts, with status `running`, and updated when it ends with its final status (`success`, `warning` when documents were rejected, `error`, `cancelled` when the request that asked for it was cancelled, or `interrupted` when the process died). A run still `running` when the scheduler starts MUST be closed as `interrupted`. Neither `cancelled` nor `interrupted` is a failure. | done |
| FR-SCH-09 | A run record MUST say what started it (`scheduled`, `manual`, `webhook` or `cli`), its mode, whether it was a dry run or forced, which documents were rejected and why, how many texts were stored and purged, and the checkpoint it ended on. | done |
| FR-SCH-10 | At startup the scheduler MUST seed each cadence's last-run time from the recorded runs, so a restart does not make every source due at once, nor make a nightly job wait another day. | done |
| FR-SCH-11 | A sync, a purge of stored text, or the retirement of a source's entries, requested from outside the scheduler MUST be queued and executed by the scheduler, one job at a time and never alongside another run of the same source (FR-SCH-05). A request MUST be cancellable until it starts and while it runs: cancelling a running request stops its work at the next document, records the runs it produced as `cancelled` rather than failed, skips the targets not yet started, and ends the request `cancelled`. A request MUST record the run it produced. | done |
| FR-SCH-12 | The scheduler MUST publish a heartbeat on every tick: when it last ran, whether syncing is approved and where that came from, the summarizer's verdict, and for each credential variable the source configuration names, whether it is set -- names and yes/no only, never a value. | done |
| FR-SCH-13 | When each source's mechanisms are next due MUST be computable as a pure function of the same inputs as FR-SCH-02, and MUST agree with it: a job `next_due` reports for "now" is a job `due` returns. | done |
| FR-SCH-14 | A run that was cancelled or interrupted MUST NOT stop its source from syncing again: it stores no checkpoint, so the next scheduled run — of any strategy — starts from the same place and completes the work left undone, and no unfinished run blocks a later one. | done |

### Key Entities

- **Job**: one thing due — a mechanism for one source (incremental, full
  scrape) or the lazy-refresh drain (no source). Carries why it is due, for
  the log line that explains a run nobody asked for.
- **Schedule state**: when each thing last ran, when the scheduler started,
  and which keys are executing now. Held and passed in, never read from a
  database by the decision, so the decision stays pure.
- **Sync request**: an outside ask — `sync`, `purge_content` or
  `retire_source` — with statuses `queued`, `running`, `done`, `failed`,
  `cancelled`; a request may name one source or `*` (all enabled sources,
  plus the manual-records source when records exist).
- **Run record**: the history row — trigger, mode, dry-run/forced flags,
  counts, duration, error, rejected documents, stored/purged text counts,
  ending checkpoint (capability 007 stores it).
- **Heartbeat**: the pulse the console reads — last tick, approval and
  origin, summarizer verdict, credential names with set/unset.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The due decision is proven for every cadence rule in
  milliseconds, with no sleeping and no database (FR-SCH-02, FR-SCH-13).
- **SC-002**: After a scheduler restart, no source is due immediately and no
  nightly job waits longer than its time of day (FR-SCH-10).
- **SC-003**: A run that fails leaves the other sources' runs untouched and
  is readable with its error afterwards (FR-SCH-03, FR-SCH-04).
- **SC-004**: No heartbeat field contains a credential value (FR-SCH-12,
  FR-ADM-15).

## Assumptions

- One scheduler process per deployment is assumed; the only cross-process
  guard is the run-records check, which fails open (KD-003).
  [NEEDS CLARIFICATION] Is an exactly-one-scheduler guarantee expected from
  the deployment (for example a compose constraint), or is the best-effort
  guard the intended design?
- A `retire_source` request soft-deletes everything a source produced; the
  source's checkpoint is left in place. [NEEDS CLARIFICATION] Should retiring
  a source also clear its checkpoint, so a re-added source starts clean?
- Nothing resets a refresh-queue row that has exhausted its attempts; the
  entry stays flagged unrefreshed. [NEEDS CLARIFICATION] Should an operator
  action or a cadence clear stuck rows?

## Known Defects and Gaps

### Defects

- **KD-001** (FR-SCH-06): The wiki and issue-tracker adapters stamp their
  checkpoints with the host's local clock — naive, no timezone, formatted to
  the minute — while the scheduler stamps everything else timezone-aware
  UTC. FR-SCH-06 requires every timestamp to be timezone-aware; a host whose
  zone differs from the source system's expectation under- or over-fetches.
  Expected: timezone-aware checkpoint stamps everywhere. Status: Scheduled
  for correction.
- **KD-002** (FR-REC-08, FR-SCH-01): A run's checkpoint is sampled at the
  end of the run, after its listing was fetched. A document that changes
  during the run, after the listing, falls into the gap between listing and
  checkpoint: no later incremental run asks about it again, so it stays
  stale until a full pass. Expected: the checkpoint sampled at the listing,
  or the run re-checking the tail. Status: Scheduled for correction.
- **KD-003** (FR-SCH-08): Startup closes *every* run still marked `running`
  as interrupted, with no age filter and no owner check — a second scheduler
  starting beside a healthy first one closes the first one's in-flight runs.
  The cross-process guard (`_elsewhere_running`) is best-effort and fails
  open. Status: Accepted as current behavior.
- **KD-004** (FR-SCH-04): The run record's status column has a database
  default of `success`, so a row inserted without an explicit status reads
  as a success. Status: Accepted as current behavior.
- **KD-005** (FR-SCH-09): A webhook-driven refresh records no run at all;
  the `webhook` trigger value is declared but never recorded on any run.
  Status: Accepted as current behavior.
- **KD-006** (FR-SCH-11): A `failed` request is terminal — nothing retries
  or resets it; the operator must queue a new one. Status: Accepted as
  current behavior.

### Gaps

- **GAP-001** (User Story 4): A refresh-queue row that has exhausted its
  attempts is never reset or cleared; the entry stays flagged unrefreshed
  forever. Status: Accepted (see the clarification under Assumptions).
- **GAP-002** (User Story 1): No deployment-level mechanism enforces a
  single scheduler; two schedulers would each decide, the run-records guard
  being the only — failing-open — brake. Status: Accepted.