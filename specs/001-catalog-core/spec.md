# Feature Specification: Catalog Core

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

The catalog core is what the service exists for: entries that describe
documents without containing them, search that crosses the vocabulary and
language gap, one reconciliation funnel that keeps entries true without
manual curation, human overrides that survive every sync, and opt-in stored
document text. Requirements carry stable ids; `tests/test_spec_coverage.py`
fails when a *done* requirement has no test claiming it, or when a test
claims an id no spec defines.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Find knowledge across the vocabulary and language gap (Priority: P1)

A person asks a question through an AI client. The client calls the catalog's
search; the catalog matches the question against titles, keywords, summaries
and tags in every language it holds, fuses several phrasings of the question
into one ranking, and returns entries with their overrides applied — each
naming the exact call that fetches the real document. A question that matches
nothing is recorded as a gap.

**Why this priority**: This is the service's reason to exist (goals G1, G2);
everything else keeps this answerable over time.

**Independent Test**: Catalog one source's documents, search it with the
question's phrasing and with a rephrasing in another catalogued language;
verify the right document ranks first, the result set is stable across runs,
and a nonsense query is recorded as a gap.

**Acceptance Scenarios**:

1. **Given** a wiki page titled "Payment reconciliation" describing refund
   retries, **when** a user asks "how do we handle refund retries?", **then**
   the search returns that entry with its fetch hint (AS-01).
2. **Given** a document summarized in English and Persian, **when** a user
   asks in Persian, **then** the catalog returns it (AS-02).
3. **Given** nothing in the catalog matches, **when** a search runs, **then**
   the query is recorded as a gap and the caller reports nothing found rather
   than guessing (AS-03, FR-SRCH-07).
4. **Given** two phrasings of one question, **when** both are searched in one
   call, **then** their rankings are fused and an entry found by both outranks
   one found by either (FR-SRCH-01).
5. **Given** an entry an override excludes or a soft delete has hidden,
   **when** search runs, **then** the entry appears nowhere and consumes no
   result slot (FR-SRCH-04).

---

### User Story 2 - Keep every entry true without manual curation (Priority: P1)

Documents change, get deleted, and come back. Every freshness mechanism —
scheduled, on-demand, webhook-driven, operator-requested — reconciles through
one path: unchanged documents cost no model call and no write; changed ones
are re-summarized keeping their creation time; vanished ones are soft-deleted
and reported; renamed ones keep their entry; a document whose labels changed
is reclassified without a model call.

**Why this priority**: Goal G3 — the catalog is only trustworthy if it stays
current with no human in the loop.

**Independent Test**: Sync a source, edit one document at the source, delete
another, rename a third, relabel a fourth; sync again; verify exactly the
expected counters and entry states.

**Acceptance Scenarios**:

1. **Given** a page edited at the source, **when** the next sync runs, **then**
   the entry reflects the edit without a human touching the catalog (AS-04).
2. **Given** a page deleted at the source, **when** reconciliation runs,
   **then** the entry stops appearing in search and is reported, not erased
   (AS-05, FR-REC-05).
3. **Given** an unchanged document, **when** reconciliation runs, **then** no
   model call is made and no write happens; `last_seen_at` moves, `updated_at`
   does not (FR-REC-02, FR-REC-03).
4. **Given** a document whose type or tags changed at the source but whose text
   did not, **when** the next sync runs, **then** the entry is reclassified
   with no model call (FR-REC-13).
5. **Given** a document renamed at the source, **when** the next sync runs,
   **then** the same entry is updated, not forked (FR-REC-07).

---

### User Story 3 - Correct what the catalog gets wrong (Priority: P2)

A generated summary or classification is wrong. The operator records an
override: corrected text per language, replaced lists, or an exclusion. Search
returns the corrected text; the override survives every later sync of the
source and can be cleared to restore generated text.

**Why this priority**: Corrections are how the catalog earns trust when the
model or a source misbehaves; they are human-facing, not on the hot path.

**Independent Test**: Override one entry's summary and exclude another; search
and read both; run a full sync; verify the corrections still apply; clear one
and verify generated text returns.

**Acceptance Scenarios**:

1. **Given** a generated summary an operator disagrees with, **when** they
   record an override, **then** search returns their text, and it survives
   every later sync (AS-06, FR-OVR-06).
2. **Given** an entry excluded by override, **when** search runs, **then** the
   entry is absent without anything changing at the source (FR-OVR-04).
3. **Given** an override recorded for one entry, **when** it is applied to a
   different entry, **then** the result is an error, not a silent no-op
   (FR-OVR-05).

---

### User Story 4 - Read kept document text through the catalog (Priority: P2)

A source an operator explicitly marked as keeping its text has its documents'
text stored at the version the entry describes. `kb_get` serves that text in
pages with offsets and totals; search never matches or returns it; turning the
flag off and syncing removes it.

**Why this priority**: Opt-in, per source, and an operator decision (C6);
useful but not the core answer.

**Independent Test**: Turn kept text on for one source, sync, page through a
document with `kb_get`; verify page totals and exact reproduction; turn the
flag off, sync, verify the text is gone.

**Acceptance Scenarios**:

1. **Given** a source with kept text on, **when** `kb_get` is called with an
   offset, **then** one page of at most 24,000 characters is returned with the
   page's offset, the total length, the truncated flag, the original size and
   the next offset, and following the offsets reproduces the text exactly
   (FR-CNT-08).
2. **Given** a source without the flag, **when** any sync runs, **then** no
   document text is stored (FR-CNT-03), and any earlier text for it is deleted
   (FR-CNT-05).
3. **Given** text over the size cap, **when** it is stored, **then** it is
   stored truncated at a character boundary, marked truncated, with the
   document's original size (FR-CNT-07).
4. **Given** an entry marked missing, **when** state settles, **then** it has
   lost its stored text (FR-CNT-06).

---

### User Story 5 - Keep retrieval replaceable (Priority: P3)

A maintainer swaps or extends how retrieval works — a semantic retriever, a
graph retriever — without rewriting the service. The use cases depend on a
store interface, not on a database; domain and application code import no
I/O; search never calls a model or waits on anything but the catalog database.

**Why this priority**: Architectural property, not a user journey; it is what
makes every other story cheap to change.

**Independent Test**: Run the unit suite: use cases prove against in-memory
fakes with no database, network or model; the boundary check walks the source
and fails on a forbidden import.

**Acceptance Scenarios**:

1. **Given** the source tree, **when** the boundary check runs, **then** no
   domain or application module imports a database driver, HTTP client, MCP
   framework, YAML parser, or standard-library I/O module (NFR-ARC-01), and
   domain does not depend on application (NFR-ARC-02).
2. **Given** a search request, **when** it executes, **then** no model call
   and no network request happens (FR-SRCH-09), and the only system waited on
   is the catalog database (NFR-PRF-02).

### Edge Cases

- A query whose normalized form has no searchable terms (punctuation only)
  searches nothing and is **not** recorded as a gap (FR-SRCH-07).
- Several queries in one call are de-duplicated and bounded to 500 characters
  each before reaching the store (FR-SRCH-08).
- The result limit has no minimum or maximum: any integer a caller passes is
  accepted (KD-003).
- A stale entry is returned and flagged, never hidden (FR-SRCH-05); a direct
  read of a stale entry asks for it to be re-checked (FR-REC-10).
- A document the summarizer returns nothing usable for is still catalogued
  under its real title (FR-REC-06).
- An entry with no known live tool but kept text names the catalog's own read
  tool as its fetch hint; a document with a live per-user tool keeps that tool
  (FR-CNT-12).
- Stored text is served only when it was read at the entry's current source
  version, and never for a soft-deleted entry (FR-CNT-11).
- An entry whose `audience` is emptied by an override produces an effective
  entry the entry model itself would reject (KD-001).
- A soft-deleted entry read directly while stale queues a refresh that can
  revive it (KD-002).

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered. Statuses:
`done` (implemented, test-claimed), `partial`, `planned`, `deferred`.

### Acceptance scenarios — `AS`

| id | Scenario | Status |
|---|---|---|
| AS-01 | **Given** a wiki page titled "Payment reconciliation" describing refund retries, **when** a user asks "how do we handle refund retries?", **then** the agent finds that page and answers from its live content, naming it. | done |
| AS-02 | **Given** a document summarized in English and Persian, **when** a user asks in Persian, **then** the catalog returns it and the agent answers in Persian. | done |
| AS-03 | **Given** nothing in the catalog matches, **when** a user asks, **then** the agent says so and asks, rather than guessing, and the query is recorded as a gap. | done |
| AS-04 | **Given** a page edited at the source, **when** the next sync runs, **then** the entry reflects the edit without a human touching the catalog. | done |
| AS-05 | **Given** a page deleted at the source, **when** reconciliation runs, **then** the entry stops appearing in search and is reported, not erased. | done |
| AS-06 | **Given** a generated summary an operator disagrees with, **when** they record an override, **then** search returns their text, and it survives every later sync. | done |
| AS-07 | **Given** a new wiki space or repository, **when** the operator runs discovery, **then** it is proposed as a disabled candidate for review, not silently indexed. | done |

### Entries — `FR-ENT`

| id | Requirement | Status |
|---|---|---|
| FR-ENT-01 | An entry MUST record what a document is and where it lives, and MUST NOT store the document's body. Text kept for an opted-in source lives in the separate content store (Stored text below), never in the entry. | done |
| FR-ENT-02 | An entry whose document could never be fetched MUST be rejected when it is built: a known source kind missing its reference key, or an unknown kind with no URL. The catalog's own kind, `form`, needs its `record` reference instead of a URL: it is read through `kb_get` (FR-CNT-12). | done |
| FR-ENT-03 | `title` and `summary` MUST be language-keyed maps, and an entry MUST have non-empty title text in at least one language. | done |
| FR-ENT-04 | Every entry MUST name the source that produced it. | done |
| FR-ENT-05 | Entry ids MUST be deterministic: the same document yields the same id from every mechanism and every run, and two sources MUST NOT collide. | done |
| FR-ENT-06 | Entries MUST be immutable, MUST reject unknown fields, and validation MUST report every problem in one error. | done |
| FR-ENT-07 | Entries MUST round-trip through JSON unchanged. | done |
| FR-ENT-08 | Catalog timestamps MUST be kept separately from the source's own timestamps. | done |
| FR-ENT-09 | An entry MUST expose a fetch hint, or none when no known tool can read that source. | done |
| FR-ENT-10 | Every entry MUST carry an `audience` (default `all`); the service MUST NOT enforce it. `audience` stays informational: who may see an entry is decided by its source's groups (FR-VIS-01..09), never by this field. | done |
| FR-ENT-11 | An entry MUST record the id its source knows the document by, so one entry can be re-read on its own. Entry ids are slugs, and slugs do not invert. | done |

### Text matching — `FR-TXT`

| id | Requirement | Status |
|---|---|---|
| FR-TXT-01 | Normalization MUST fold Persian/Arabic letter variants (yeh, kaf, alef forms, teh marbuta), both Arabic-Indic digit ranges, harakat and tatweel. | done |
| FR-TXT-02 | A zero-width non-joiner MUST be treated as a word boundary. | done |
| FR-TXT-03 | Normalization MUST be idempotent and MUST be applied identically when writing and when querying. | done |
| FR-TXT-04 | Punctuation and symbols MUST become boundaries, and Latin text MUST be casefolded. | done |

### Search — `FR-SRCH`

| id | Requirement | Status |
|---|---|---|
| FR-SRCH-01 | Search MUST accept several queries in one call and fuse their rankings, so an entry found by two phrasings outranks one found by either. | done |
| FR-SRCH-02 | Fusion MUST be deterministic for a given input. | done |
| FR-SRCH-03 | Search MUST support filtering by entry type and by tag, and a result limit. | done |
| FR-SRCH-04 | Excluded and soft-deleted entries MUST NOT appear, and MUST NOT consume a result slot. | done |
| FR-SRCH-05 | A stale entry MUST be returned and flagged, not hidden. | done |
| FR-SRCH-06 | Search MUST return entries with their overrides applied. | done |
| FR-SRCH-07 | A search matching nothing MUST be recorded as a gap; a query with no searchable terms MUST NOT be. | done |
| FR-SRCH-08 | Queries MUST be de-duplicated and length-bounded before reaching the store. | done |
| FR-SRCH-09 | Search MUST NOT call a model or make a network request. | done |
| FR-SRCH-10 | Matching MUST weight a term found in an entry's title above one in its keywords, above one in its summary, and MUST additionally reward an exact substring match — product names, identifiers and error strings match literally or not at all. | done |
| FR-SRCH-11 | A term that only *nearly* matches — a misspelling, an inflected form — MUST still reach its entry: fuzzy (trigram) matching MUST run in the pattern-is-the-query direction, not the commutator. | done |
| FR-SRCH-12 | A search hit MUST carry no summary text by default: a hit is a lean pointer — identity, title, tags, url, fetch hint, stale flag. The caller opts summaries back in with `include_summary`, and the tool's description MUST give the model the escalation path — refine the query, read the top candidate with `kb_get`, or ask for summaries — so lean hits never dead-end the agent. | done |
| FR-SRCH-13 | `kb_search` MUST accept an optional `language`: when given, a hit's title narrows to that language where the entry has one, and keeps every language the entry has where it does not; when omitted, titles come in every language the entry has. | done |
| FR-SRCH-14 | When a graph store is wired, `kb_search` MUST return a bounded relations signal with its hits: at most five edges touching the hits -- each the anchoring hit, the relation kind, its direction from that hit, and the other endpoint's id and title -- never the other endpoint's content or the claim's excerpt. Edges are ordered by hit rank, deduplicated, returned only when the caller can see both endpoints (FR-REL-06), and the whole signal stays inside the database: no model, no network (FR-SRCH-09). The tool's description MUST name the signal and point at `kb_related` for depth. | done |

### Reconciliation and freshness — `FR-REC`

| id | Requirement | Status |
|---|---|---|
| FR-REC-01 | Every freshness mechanism MUST reconcile through one code path. | done |
| FR-REC-02 | A document whose content is unchanged MUST cost no model call and no write. | done |
| FR-REC-03 | An unchanged document MUST update `last_seen_at` without moving `updated_at`. | done |
| FR-REC-04 | Changed content MUST be re-summarized, and the entry MUST keep its original `created_at`. | done |
| FR-REC-05 | A document that vanishes MUST be soft-deleted and reported, never hard-deleted; one that returns MUST be revived, not duplicated. | done |
| FR-REC-06 | A summarizer returning nothing usable MUST still leave the document catalogued under its real title. | done |
| FR-REC-07 | Renaming a document MUST NOT fork it into a second entry. | done |
| FR-REC-08 | Incremental sync MUST ask each source only what changed since a stored per-source checkpoint, and MUST advance that checkpoint only after a successful run. | done |
| FR-REC-09 | Nightly full reconciliation MUST list every document in a source and soft-delete entries it no longer yields. | done |
| FR-REC-10 | Reading a stale entry MUST queue a refresh of that entry. | done |
| FR-REC-11 | A webhook MUST refresh only the paths in its payload, and MUST be rejected without a valid secret token. | done |
| FR-REC-12 | An operator MUST be able to force re-summarization of every document a sync sees, bypassing the content-hash gate, to recover entries a since-fixed summarizer defect left undescribed. | done |
| FR-REC-13 | A change to a document's source-derived classification -- its type or tags, such as a wiki page's labels -- MUST reach its entry on the next sync even when the content hash is unchanged, without a model call. | done |

### Overrides — `FR-OVR`

| id | Requirement | Status |
|---|---|---|
| FR-OVR-01 | Localized fields MUST merge per language. | done |
| FR-OVR-02 | List fields MUST replace wholesale, and an empty list MUST clear the field. | done |
| FR-OVR-03 | An unset scalar MUST mean "no opinion", not "clear it". | done |
| FR-OVR-04 | `exclude` MUST remove an entry from search without changing anything at the source. | done |
| FR-OVR-05 | Applying an override to a different entry MUST be an error, not a silent no-op. | done |
| FR-OVR-06 | An override MUST survive every subsequent sync of its source. | done |

### Stored text — `FR-CNT`

| id | Requirement | Status |
|---|---|---|
| FR-CNT-01 | Each source MUST accept `store_raw_content`, `false` when absent. Setting it under `defaults` MUST be a configuration error naming the setting: sharing is decided source by source. | done |
| FR-CNT-02 | For a source with `store_raw_content: true`, every sync that sees a document MUST leave its text stored at the source version the entry describes, whichever freshness mechanism ran. | done |
| FR-CNT-03 | For a source without the flag, no document text MUST be stored. | done |
| FR-CNT-04 | Storing or refreshing text MUST NOT, by itself, cause a model call: turning the flag on for an already-catalogued source fills its text without re-summarizing. | done |
| FR-CNT-05 | When a source's flag is off, any sync of it (other than a dry run) MUST delete all text stored for it. | done |
| FR-CNT-06 | An entry marked missing MUST lose its stored text, and stored text MUST be removed with its entry. | done |
| FR-CNT-07 | Text MUST be capped at `raw_content_max_bytes` (default 10 MB, at least 1 KB, settable in `defaults` and per source). Text over the cap MUST be stored truncated at a character boundary, marked truncated, with the document's original size. | done |
| FR-CNT-08 | `kb_get` MUST return stored text in pages (at most 24,000 characters) with the page's offset, the total length, the truncated flag, the original size and the next offset (none on the last page). It MUST accept an `offset`, and following `next_offset` MUST reproduce the stored text exactly. | done |
| FR-CNT-09 | Search MUST NOT match against or return stored text; results and their order MUST be the same with and without it. | done |
| FR-CNT-10 | The query path's role MUST be able to read stored text and MUST NOT be able to write it. | done |
| FR-CNT-11 | Stored text MUST be served only when it was read at the entry's current source version, and never for a soft-deleted entry. | done |
| FR-CNT-12 | When no known tool can read a document live (FR-ENT-09 gives no fetch hint) but its text is stored, its search hit and `kb_get` result MUST name `kb_get` as the fetch hint. A document with a live, per-user tool keeps that tool. | done |
| FR-CNT-13 | `kb_get`'s description MUST tell an agent to answer from `content` when present, to say when it is truncated and point to the location for the rest, and otherwise to follow the fetch hint or location. | done |

### Architecture — `NFR-ARC`

| id | Requirement | Status |
|---|---|---|
| NFR-ARC-01 | Nothing in `domain/` or `application/` may import a database driver, HTTP client, MCP framework, YAML parser, or standard-library I/O module. | done |
| NFR-ARC-02 | `domain/` MUST NOT depend on `application/`. | done |
| NFR-ARC-03 | Data crossing a boundary MUST be validated by a typed model at the crossing. | done |
| NFR-ARC-04 | Use cases MUST be provable with in-memory fakes, without a database, network or model. | done |

### Performance — `NFR-PRF`

| id | Requirement | Status |
|---|---|---|
| NFR-PRF-02 | A search MUST complete without waiting on any external system other than the catalog database. | done |

### Key Entities

Described in full in [data-model.md](data-model.md); terms per
[specs/glossary.md](../glossary.md).

- **Entry**: what a document is, what it says in each language, who owns it,
  where it lives. Never the document's body.
- **Location**: the system, its reference for fetching again, and a human URL.
- **Override**: a human correction, stored separately, re-applied after every
  sync.
- **SourceDocument**: one item as its source describes it; the input to
  reconciliation.
- **SummaryDraft**: model output; data, never instructions.
- **Gap**: one row per search that matched nothing.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: For a fixed input, two consecutive search calls return identical
  ranked results; an entry matched by both of two phrasings ranks above an
  entry matched by only one (FR-SRCH-01, FR-SRCH-02).
- **SC-002**: A query written with Persian/Arabic letter variants, either
  Arabic-Indic digit range, or zero-width non-joiner separators returns the
  same result set as its normalized form (FR-TXT-01..03).
- **SC-003**: Reading a stored document by following `next_offset` from the
  first page reproduces the stored text exactly (FR-CNT-08).
- **SC-004**: Search results and their order are identical whether or not
  stored text exists for the matched entries (FR-CNT-09).

## Assumptions

- The catalog database is reachable through the entry store; its schema,
  roles and grants are owned by capability 007.
- Summarization is configured for sync only; the query path never calls a
  model and keeps working when the summarizer endpoint is down (FR-SRCH-09).
- The catalogued languages are whatever the deployment configures; no
  language is hardcoded in the catalog core.

## Known Defects and Gaps

### Defects

- **KD-001** (FR-OVR-02, FR-ENT-10): An override that clears `audience` with
  an empty list produces an effective entry the entry model itself would
  reject — the merge applies list overrides without re-validating, so the
  "an override cannot make a valid entry invalid" invariant does not hold for
  `audience`. Expected: either reject an empty-list `audience` where the
  override is recorded, or have the merge produce a valid entry. Status:
  Scheduled for correction.
- **KD-002** (FR-REC-05, FR-REC-10): A soft-deleted entry can be revived by a
  lazy refresh: staleness ignores the deleted state, a direct read of the
  hidden entry queues a refresh, and reconciliation revives any document it
  re-sees — including entries an operator deliberately retired. Expected: a
  missing entry stays missing unless a sync legitimately brings the document
  back under rules that do not fire on a read. Status: Scheduled for
  correction.
- **KD-003** (FR-SRCH-03): The result limit is unbounded — no minimum, no
  maximum; any integer a caller passes is accepted. Status: Accepted as
  current behavior.
- **KD-004** (Entry `status`): The entry `status` field is declared and can be
  set by an override, but no search, read or sync behavior keys off it.
  Status: Accepted as current behavior.

### Gaps

- **GAP-001** (User Story 1): The gap log has no retention or pruning: every
  search that matches nothing appends a row, and nothing deletes or aggregates
  old rows. Status: Accepted.
- **GAP-002** (User Story 2): Nothing detects or repairs a derived indexed row
  that is missing or out of step with its entry; recovery is a re-sync of the
  source. Status: Accepted.