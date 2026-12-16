# Knowledge Manager: knowledge catalog (`kb`) — software requirements specification

| | |
|---|---|
| **Spec ID** | SPEC-KB-001 |
| **Status** | Active — implemented (see §12) |
| **Version** | 3.0.0 |
| **Last updated** | 2026-11-27 |
| **Implements** | the `kb` service: MCP server, scheduler, webhook receiver, CLI and admin console |
| **Related** | [`AGENTS.md`](../AGENTS.md), [`CONFIGURATION.md`](CONFIGURATION.md), [`OPERATOR_GUIDE.md`](OPERATOR_GUIDE.md), [`README.md`](../README.md) |

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119.

This specification is **executable**. Every requirement carries a stable id;
`tests/test_spec_coverage.py` fails when a requirement marked *done* has no
test claiming it, or when a test claims an id this document does not define.
Behavior changes here first, then in code.

---

## 1. Purpose

An AI assistant that can read Jira and Confluence still has no idea what
knowledge exists in an organization or where it lives. A question phrased in one
team's vocabulary misses a document written in another's, because keyword search
over a wiki finds only literal matches. The assistant fills the gap by assuming,
and an assumption about what a product, term or team means is indistinguishable
from a fact to the person reading the answer.

This service builds a **catalog**: a searchable record of what each piece of
knowledge is, what it is about in each language, who owns it, and exactly where
it lives — so a client follows a real reference to a real document instead of
inventing one. It is served over MCP and is self-contained: a Postgres database,
the service, and the sources it reads.

## 2. Goals and non-goals

**Goals**

- G1. Make organizational knowledge discoverable across the vocabulary and
  language gap between a question and a document.
- G2. Keep every answer traceable to a real document the agent actually read.
- G3. Stay current automatically, with no manual curation step in the loop.
- G4. Run on a plain Postgres, with no embeddings model and no dedicated
  retrieval service -- and keep retrieval behind a port (§11).

**Non-goals**

- N1. Not a document store: entries never hold document bodies. The one
  exception is opt-in: a source an operator explicitly marks
  `store_raw_content` has its documents' text kept beside their entries, so
  agents can read it (§6.10, C6).
- N2. Not an authoring tool: knowledge stays where its authors already write it.
  The one deliberate exception is the `form` source (FR-SRC-07): short records an
  operator writes in the admin console for knowledge that has no home anywhere
  else.
- N3. Not an access-control system: source systems enforce their own
  permissions. The one exception is coarse visibility per source: an operator
  may restrict a source's entries to named groups, and a caller without group
  information sees only unrestricted sources (§6.12, C4). There is no per-entry
  or per-user access.

## 3. Glossary

| Term | Meaning |
|---|---|
| **Catalog** | The derived, searchable set of entries. Rebuildable from sources at any time. |
| **Entry** | One record describing one source document: what it is, what it is about, where it lives. |
| **Source** | A configured system the catalog reads: a set of wiki spaces, repository scopes, an issue-tracker query, an HTTP endpoint. |
| **Source document** | One item as its source describes it, before the catalog forms an opinion. |
| **Fetch hint** | The tool name and arguments an agent uses to read the real document. |
| **Override** | A human correction applied on top of a generated entry. |
| **Reconcile** | Compare one source document against the catalog and update it. |
| **Stale** | The catalog's summary may lag the document; the document itself is always read live. |
| **Stored content** | One document's text, kept beside its entry only for a source marked `store_raw_content`, at the version the entry describes. Derived, like the rest of the catalog. |
| **Gap** | A search that matched nothing — evidence of knowledge nobody has written down. |

## 4. Users and acceptance scenarios

**Primary users:** people asking questions through an AI client that calls the
catalog's MCP tools. **Secondary user:** the operator who configures sources and
reviews overrides.

| id | Scenario | Status |
|---|---|---|
| AS-01 | **Given** a wiki page titled "Payment reconciliation" describing refund retries, **when** a user asks "how do we handle refund retries?", **then** the agent finds that page and answers from its live content, naming it. | done |
| AS-02 | **Given** a document summarized in English and Persian, **when** a user asks in Persian, **then** the catalog returns it and the agent answers in Persian. | done |
| AS-03 | **Given** nothing in the catalog matches, **when** a user asks, **then** the agent says so and asks, rather than guessing, and the query is recorded as a gap. | done |
| AS-04 | **Given** a page edited at the source, **when** the next sync runs, **then** the entry reflects the edit without a human touching the catalog. | done |
| AS-05 | **Given** a page deleted at the source, **when** reconciliation runs, **then** the entry stops appearing in search and is reported, not erased. | done |
| AS-06 | **Given** a generated summary an operator disagrees with, **when** they record an override, **then** search returns their text, and it survives every later sync. | done |
| AS-07 | **Given** a new wiki space or repository, **when** the operator runs discovery, **then** it is proposed as a disabled candidate for review, not silently indexed. | done |

## 5. Key entities

| Entity | Fields | Notes |
|---|---|---|
| **Entry** | `id`, `type`, `title{lang}`, `summary{lang}`, `keywords`, `tags`, `aliases`, `owner_team`, `audience`, `status`, `location`, `source_id`, `source_version`, `content_hash`, `created_at`, `updated_at`, `source_created_at`, `source_updated_at`, `last_seen_at`, `deleted_at` | `type` ∈ {doc, spec, product, system, team, person, term} |
| **Location** | `kind`, `ref{}`, `url` | `kind` names the system; `ref` is what that system needs to fetch the document again |
| **Override** | `entry_id`, any entry field, `exclude`, `note` | Stored separately from entries; re-applied after every sync |
| **SourceDocument** | `source_id`, `external_id`, `title`, `body`, `location`, `type`, `version`, timestamps, `tags`, `owner_team` | The input to reconciliation |
| **SummaryDraft** | `title{lang}`, `summary{lang}`, `keywords`, `aliases` | Model output; data, never instructions |
| **Gap** | `query`, `at` | One row per search that matched nothing |

## 6. Functional requirements

### 6.1 Entries — `FR-ENT`

| id | Requirement | Status |
|---|---|---|
| FR-ENT-01 | An entry MUST record what a document is and where it lives, and MUST NOT store the document's body. Text kept for an opted-in source lives in the separate content store (§6.10), never in the entry. | done |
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

### 6.2 Text matching — `FR-TXT`

| id | Requirement | Status |
|---|---|---|
| FR-TXT-01 | Normalization MUST fold Persian/Arabic letter variants (yeh, kaf, alef forms, teh marbuta), both Arabic-Indic digit ranges, harakat and tatweel. | done |
| FR-TXT-02 | A zero-width non-joiner MUST be treated as a word boundary. | done |
| FR-TXT-03 | Normalization MUST be idempotent and MUST be applied identically when writing and when querying. | done |
| FR-TXT-04 | Punctuation and symbols MUST become boundaries, and Latin text MUST be casefolded. | done |

### 6.3 Search — `FR-SRCH`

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

### 6.4 Reconciliation and freshness — `FR-REC`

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

### 6.4a Scheduling — `FR-SCH`

| id | Requirement | Status |
|---|---|---|
| FR-SCH-01 | The scheduler MUST run each mechanism at the cadence its configuration gives (`every: 15m`, `at: "03:00"`), per source, and MUST NOT run a disabled one at all. | done |
| FR-SCH-02 | Deciding what is due MUST be a pure function of the configuration, the last run times and the current time — testable without sleeping, and without a database. | done |
| FR-SCH-03 | A source whose run fails MUST NOT stop the other sources or the scheduler; the failure MUST be recorded and the next cadence attempted. | done |
| FR-SCH-04 | Every run MUST be recorded with its counts, duration and error, so "is this thing still working" is answerable after the fact. | done |
| FR-SCH-05 | A run MUST NOT start while another run for the same source is still going, however slow that one is. | done |
| FR-SCH-06 | A scheduled time of day MUST be interpreted in the deployment's own timezone (`TIMEZONE`, an IANA name, default UTC), and an unknown zone MUST fail at startup naming the value. Every timestamp MUST be timezone-aware, so everything that compares instants stays correct regardless. | done |
| FR-SCH-07 | When a summarizer is configured, a scheduled run that would summarize (an incremental or full sync, or a lazy refresh) MUST first confirm the summarizer passes the same check `sync` requires (FR-CFG-09), and MUST NOT run, recording the failure as that run's error, when it does not. The verdict MAY be reused for a short while so several jobs due together cost one probe. | done |
| FR-SCH-08 | A run MUST be recorded when it starts, with status `running`, and updated when it ends with its final status (`success`, `warning` when documents were rejected, or `error`). A run still `running` when the scheduler starts MUST be closed as an error saying it was interrupted. | done |
| FR-SCH-09 | A run record MUST say what started it (`scheduled`, `manual`, `webhook` or `cli`), its mode, whether it was a dry run or forced, which documents were rejected and why, how many texts were stored and purged, and the checkpoint it ended on. | done |
| FR-SCH-10 | At startup the scheduler MUST seed each cadence's last-run time from the recorded runs, so a restart does not make every source due at once, nor make a nightly job wait another day. | done |
| FR-SCH-11 | A sync, a purge of stored text, or the retirement of a source's entries, requested from outside the scheduler MUST be queued and executed by the scheduler, one job at a time and never alongside another run of the same source (FR-SCH-05). A request MUST be cancellable until it starts, and MUST record the run it produced. | done |
| FR-SCH-12 | The scheduler MUST publish a heartbeat on every tick: when it last ran, whether syncing is approved and where that came from, the summarizer's verdict, and for each credential variable the source configuration names, whether it is set -- names and yes/no only, never a value. | done |
| FR-SCH-13 | When each source's mechanisms are next due MUST be computable as a pure function of the same inputs as FR-SCH-02, and MUST agree with it: a job `next_due` reports for "now" is a job `due` returns. | done |

### 6.5 Overrides — `FR-OVR`

| id | Requirement | Status |
|---|---|---|
| FR-OVR-01 | Localized fields MUST merge per language. | done |
| FR-OVR-02 | List fields MUST replace wholesale, and an empty list MUST clear the field. | done |
| FR-OVR-03 | An unset scalar MUST mean "no opinion", not "clear it". | done |
| FR-OVR-04 | `exclude` MUST remove an entry from search without changing anything at the source. | done |
| FR-OVR-05 | Applying an override to a different entry MUST be an error, not a silent no-op. | done |
| FR-OVR-06 | An override MUST survive every subsequent sync of its source. | done |

### 6.6 Source configuration — `FR-CFG`

| id | Requirement | Status |
|---|---|---|
| FR-CFG-01 | The source config MUST support `${VAR}` and `${VAR:-default}` anywhere, for any variable, with no predefined set. | done |
| FR-CFG-02 | An unset `${VAR}` MUST fail naming the file, line and variable. | done |
| FR-CFG-03 | Interpolated values MUST be coerced to the type the field expects. | done |
| FR-CFG-04 | Credentials MUST be referenced by variable name only; no secret may appear in the config, and resolved secrets MUST be redacted from logs and errors. | done |
| FR-CFG-05 | Syncing MUST be switchable off for every source at once, from the configuration (`approved: false`) or from the environment (`SOURCES_APPROVED`), with the environment winning and every command reporting which one it used. It defaults to on: the gate that protects a newly discovered source is that source's own `enabled: false`. | done |
| FR-CFG-06 | Discovery MUST draft the config from what each system contains, writing every candidate `enabled: false`, and MUST NOT rewrite a line an operator has edited. | done |
| FR-CFG-08 | The summarizer URL MUST be an OpenAI-compatible **base** URL, normalized on the way in (a trailing `/chat/completions` or slash is accepted and stripped), and rejected at startup if it is not a URL at all. Compatibility MUST be verifiable against the running endpoint, not assumed. | done |
| FR-CFG-07 | Each freshness mechanism MUST be switchable globally and per source, and a disabled mechanism MUST do nothing. | done |
| FR-CFG-09 | Compatibility verification (FR-CFG-08) MUST include a real completions round-trip proving the endpoint honors `response_format` and the `system` role — reachability and a served model id are not sufficient, since an endpoint can answer both while silently ignoring the rest of the request. `sync` MUST refuse to run against a summarizer that fails this, rather than degrading every document to undescribed. | done |
| FR-CFG-10 | The admin console MUST change the source configuration only in two steps: a preview that validates the edited file with the same models the scheduler loads it with and returns a readable diff and warnings, then an apply that carries the preview's file fingerprint and an explicit confirmation. A changed fingerprint MUST refuse the apply. Nothing invalid MUST be savable. | done |
| FR-CFG-11 | An edit made from the console MUST preserve the file's comments and its `${VAR}` placeholders, MUST NOT write a resolved value, and MUST NOT accept a literal credential where a variable name is expected (FR-CFG-04). | done |
| FR-CFG-12 | Every change to the source configuration MUST be kept as a revision (what, when, before and after), and a change made to the file by hand MUST be detected and recorded the same way. The database copy of the sources MUST never override the file: the file is what the scheduler reads. | done |
| FR-CFG-13 | A write of the source configuration MUST be verified by reading the file back. If it cannot be completed or does not read back as written (a full disk, a failing mount), the previous content MUST be put back and the failure reported, so the scheduler is never left with a half-written file. | done |
| FR-CFG-14 | An edit made from the console MUST NOT introduce a `${VAR}` placeholder naming any variable but one ending in `_URL`, `_URI`, `_HOST`, `_ENDPOINT` or `_DOMAIN`, nor a credential variable (`*_env`) that does not end in `_TOKEN` or `_PAT` or that belongs to another component: the scheduler resolves both from its whole environment and sends the credential to the URL the file names, so otherwise the console's token would read other components' secrets. A change to where a credential is sent MUST be shown to the operator in the approval. Values already in the file are not judged again. | done |
| FR-CFG-15 | Source ids MUST be unique without regard to case, and `form` MUST be reserved without regard to case, because entry ids are lowercased and ids differing only by case would share one namespace. | done |

### 6.7 Front doors — `FR-CLI`, `FR-MCP`

The CLI is the operator's door; the MCP server is the agent's. Both are thin:
they parse input, call a use case, and serialize the result.

| id | Requirement | Status |
|---|---|---|
| FR-CLI-01 | The CLI MUST print exactly one JSON document to stdout for every invocation, success or failure alike, and MUST exit 0 for any handled outcome — including a reported error. | done |
| FR-CLI-02 | The CLI MUST expose, at minimum: search, get, override (set and clear), gaps, migrate, and status. | done |
| FR-CLI-03 | A failure the operator can act on (no database, a malformed argument) MUST be reported as a structured error naming what failed, never as a traceback. | done |
| FR-CLI-05 | A `check` command MUST report whether each dependency is actually usable — the database, the summarizer endpoint, the source configuration — and name the one that is not, rather than leaving it to be discovered by a sync that quietly produces undescribed entries. | done |
| FR-CLI-06 | A `sync` run from the CLI MUST be recorded like a scheduled one (FR-SCH-08, FR-SCH-09), with trigger `cli`. | done |
| FR-CLI-04 | `status` MUST report what the catalog actually contains — entry counts by source and type, soft-deleted count, override count, the applied migrations, and the recorded gaps — so "is this thing working" is answerable without SQL. | done |
| FR-MCP-01 | The MCP server MUST expose exactly two tools, `kb_search` and `kb_get`, both read-only. | done |
| FR-MCP-02 | Each tool's schema MUST describe its arguments well enough for a model to call it correctly without reading the spec, and `kb_search` MUST accept several query strings in one call. | done |
| FR-MCP-03 | A tool MUST return a structured error rather than raising when the catalog is unreachable, so an agent can say so and carry on instead of failing the turn. | done |
| FR-MCP-04 | The server MUST NOT accept per-user variables or credentials beyond the bearer token FR-AUTH verifies: the catalog is shared, and there is nothing user-specific for a caller to supply. Who is asking is decided by a replaceable function handed to the server (FR-VIS-10) from the verified token, not by anything else in a request this server reads itself. | done |
| FR-MCP-05 | `kb_search` MUST require `catalog_queries`: the same question rewritten in the catalog's language(s) (`SUMMARY_LANGUAGES`), named in the tool's description. Both `queries` and `catalog_queries` are searched and fused. A call whose `catalog_queries` has no non-blank phrase MUST return a structured `bad_argument` error that says what to pass, not search. A schema-required argument is what makes a model translate a question out of the user's language; prose in a description does not. | done |

### 6.8 Sources — `FR-SRC`

| id | Requirement | Status |
|---|---|---|
| FR-SRC-01 | Confluence: selected spaces, page label to entry type, label exclusions. | done |
| FR-SRC-02 | Jira: documents selected by JQL. | done |
| FR-SRC-03 | GitLab: each project lists scopes; a scope is a directory walked recursively with file patterns and exclusions; `dir: "."` means the whole repository; a scope's `type` and `tags` are inherited by every entry beneath it. | done |
| FR-SRC-06 | Adding a source MUST require only one adapter and one config entry. No source's name may appear in `domain/` or `application/`, with one deliberate exception: the fetch-hint map in `entry.py`, where adding a kind means naming a tool a client can call — a decision, not a side effect. | done |
| FR-SRC-07 | The built-in source `form` MUST present the manual records written in the admin console (§6.11) as documents, so they reach the catalog through the same funnel as every other source (FR-REC-01). A record removed from it MUST be soft-deleted by the next full pass (FR-REC-09), and the scheduler MUST bring the records and the catalog into step by itself when a request to do so was lost. Its text MUST always be kept (§6.10), and `form` MUST NOT be usable as the id of a configured source. | done |

### 6.9 Provisioning — `FR-INI`

`kb init` is the one command that makes a deployment ready, and the only thing
that creates roles, schema or grants. It runs as the database owner and is safe
to run on every start and after every upgrade.

| id | Requirement | Status |
|---|---|---|
| FR-INI-01 | `kb init` MUST create the query path's database role (`kb_reader`) with the configured password, and the console's (`kb_admin`) only when a password for it is configured. On a re-run it MUST reset the password to the configured one rather than fail. | done |
| FR-INI-02 | `kb init` MUST apply every migration not yet recorded, once each, and report which it applied. | done |
| FR-INI-03 | `kb init` MUST grant each role exactly what it is for (NFR-DEP-05, FR-ADM-04) after the schema exists, and a re-run MUST leave the grants as they were. | done |
| FR-INI-04 | `kb init` MUST write the source configuration from the shipped template when the file is missing, MUST replace an empty directory standing where the file should be, and MUST NOT touch a file that exists. | done |
| FR-INI-05 | `kb init` MUST report a missing required setting by name and create nothing. | done |
| FR-INI-06 | The repository MUST ship the directory the source configuration is written into, so a container running as the operator's own user can create the file there instead of finding a root-owned directory Docker made. | done |

### 6.10 Raw content — `FR-CNT`

Opt-in, per source.
The sync already holds every body it summarizes, so keeping it needs no new
fetching and no credentials on the query path. What turning it on means is
stated in C6.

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

### 6.11 Admin console — `FR-ADM`

A web console for the operator, in its own service (NFR-DEP-08). It is a human's
front door, not an agent's: nothing here is an MCP tool, and the one component
that holds source credentials, the scheduler, stays the only one that writes the
catalog -- the console asks it to, through a queue (FR-SCH-11).

| id | Requirement | Status |
|---|---|---|
| FR-ADM-01 | The console MUST refuse to start without an admin token of at least 32 characters, and MUST compare tokens in constant time. Without a valid session or the token, every endpoint but the health check MUST answer 401. | done |
| FR-ADM-02 | Login MUST issue a signed, `HttpOnly`, `SameSite=Strict` session cookie that stops working when the token changes. Repeated failed logins MUST be slowed down. | done |
| FR-ADM-03 | A request that changes anything MUST carry the console's own header and, when the browser sends an `Origin`, one that matches the console; otherwise it MUST be refused with 403. | done |
| FR-ADM-04 | The console MUST NOT write the catalog (entries, kept text, overrides, checkpoints). Its database role MUST be able to read everything and write only the console's own tables. | done |
| FR-ADM-05 | The overview MUST report what `status` reports (FR-CLI-04) and, besides, whether the scheduler is alive (FR-SCH-12), whether syncing is approved and where that came from (FR-CFG-05), what is queued, and how the last day's runs went. | done |
| FR-ADM-06 | Runs MUST be listable by source, status and mode, newest first and paged, and each run MUST be readable in full (FR-SCH-09). | done |
| FR-ADM-07 | The schedule view MUST list, for every source and mechanism, its cadence, its last run and its next due time (FR-SCH-13), and MUST show a disabled mechanism as disabled rather than omit it. | done |
| FR-ADM-08 | An operator MUST be able to request a sync of one source or of every enabled source, as incremental or full, as a dry run, and forced (FR-REC-12), and to cancel a request that has not started. The request MUST return at once; its progress and result are read from the run it produces. | done |
| FR-ADM-09 | An operator MUST be able to request that a source's kept text be purged (FR-CNT-05). The request MUST warn that the next sync restores it while the source still keeps text. | done |
| FR-ADM-10 | The console MUST list what needs attention: failed and warning runs with the documents they rejected, failed refreshes, and the gap log (FR-SRCH-07): what people searched for and did not find. | done |
| FR-ADM-11 | An operator MUST be able to create, edit and delete sources through the two-step flow of FR-CFG-10, including a source's mechanisms, its kept-text setting and the global approval switch. Turning kept text on MUST warn that every catalog user can then read that text (C6). | done |
| FR-ADM-12 | An operator MUST be able to create, edit and delete manual records for the `form` source, each with a title and a summary per configured language, a body, a type, tags, keywords and an owner, and MUST be told the record's text is readable by every catalog user. Saving MUST queue the sync that publishes it. | done |
| FR-ADM-13 | An operator MUST be able to ask for a summary of a record's content on demand. The result MUST be a draft: nothing is stored until the operator saves it, and a stored draft MUST reach the entry without another model call. Saving only the summary MUST still update the entry. | done |
| FR-ADM-14 | An operator MUST be able to read a stored record the way an agent does: in pages with the same offsets and totals as `kb_get` (FR-CNT-08). | done |
| FR-ADM-16 | An operator MUST be able to retire the entries of a source that is no longer configured, so they stop appearing in search. Retiring is the soft delete of FR-REC-05 -- the entries are reported, not erased, and come back if the source returns -- and removes their stored text (FR-CNT-06). Deleting a source from the console MUST say that its entries otherwise stay searchable, and offer to retire them. | done |
| FR-ADM-15 | No response MUST contain the value of an environment variable, a token or a password; a credential is reported only as set or not set. | done |
| FR-ADM-17 | The console's health check MUST fail when the database cannot be reached, so a console holding a dead connection is not reported healthy. | done |
| FR-ADM-18 | A request body MUST be bounded: 1 MiB for every endpoint except saving a record, and for that the size the catalog keeps plus room for the JSON around it; a larger one MUST be refused (413) without being read in full. A record's text MUST NOT exceed the size the catalog keeps (§6.10), so what an operator saves is what agents read. | done |
| FR-ADM-19 | Saving a record that was saved by someone else since the editor opened it MUST be refused, saying so, rather than overwrite it. | done |
| FR-ADM-20 | The console MUST show what the scheduler sees where only the scheduler can see it: whether syncing is switched off by its environment, and a configuration error that stops it. Nothing the console reads from its own environment may reach a response through a `${VAR}` in the file. | done |
| FR-ADM-21 | The record editor MUST show an operator a record's summary, in every configured language, together with the control that drafts one on demand -- the summary to write or correct by hand sits directly under that control, not elsewhere in the form -- and, for a record that is published, MUST show the summary the catalog currently serves (and none for a record not yet published) so what agents are told can be compared with what is about to be saved. | done |

### 6.12 Visibility by group — `FR-VIS`

A caller is whoever the front door resolved a request to (FR-VIS-10). The catalog
never authenticates anyone itself: it takes a `Caller` -- a set of group names and
roles -- and applies the rule below. The service does not authenticate callers;
`resolve_caller` is the extension point (§11). Without a resolver, every caller
is anonymous.

| id | Requirement | Status |
|---|---|---|
| FR-VIS-01 | A source MAY carry `groups`, a list of group names. A source with neither `groups` nor `roles` (FR-VIS-13) is unrestricted: visible to every caller, including callers with no group information. | done |
| FR-VIS-02 | Each group MUST be a non-empty name of at most 128 characters with no comma and no control character, without duplicates. `groups` MUST be rejected under `defaults`. | done |
| FR-VIS-03 | The scheduler MUST record each source's visibility -- its `groups` and its `roles` -- in `source_visibility` at the start of every run that touches the source, before writing any of its entries, and when a configuration change is applied. | done |
| FR-VIS-04 | A source with no `source_visibility` row MUST be invisible to every caller. | done |
| FR-VIS-05 | A source's row MUST survive the source's removal from the configuration while it still has live entries, and be deleted when none remain. | done |
| FR-VIS-06 | Search and read use cases MUST take the caller's groups and roles (empty when unknown). An entry is visible when its source names roles and the caller holds one of them (FR-VIS-13), or when its source names no roles and is unrestricted or shares a group with the caller. | done |
| FR-VIS-07 | The visibility test MUST be applied in the query, before ranking, limits and counts, so a restricted entry affects nothing a caller can observe. | done |
| FR-VIS-08 | Reading an entry the caller cannot see MUST give the same answer as reading an id that does not exist. | done |
| FR-VIS-09 | Stored text (§6.10) MUST follow its entry: a caller who cannot see the entry cannot read its text, and gets the same answer as for a missing entry. | done |
| FR-VIS-10 | The MCP server MUST resolve who is asking through a function handed to it (`resolve_caller`). Without one, every caller MUST be anonymous: it sees only unrestricted sources. | done |
| FR-VIS-11 | A resolver that raises MUST NOT fail the request: the caller is treated as anonymous (fail closed) and the failure is logged. | done |
| FR-VIS-12 | The CLI, the scheduler and the admin console are operator tools and MUST see every source regardless of groups. | done |
| FR-VIS-13 | A source MAY carry `roles`, a list of role names that follow FR-VIS-02's shape rules; `roles` MUST be rejected under `defaults`. When a source's `roles` is non-empty, the source is visible only to a caller holding at least one of them and its `groups` are ignored for access (roles gate it); when `roles` is empty, the group rule of FR-VIS-06 applies. | done |

### 6.13 Caller authentication and roles — `FR-AUTH`

When the OIDC provider is configured (`OIDC_ISSUER` and `OIDC_AUDIENCE`), the MCP
front door verifies each caller's bearer token against that provider and resolves
the verified token into a `Caller`: its groups, its roles, and -- for the fixed
role `admin` -- operator status under FR-VIS-12's rule. The service knows the
provider only through its issuer URL; no product is named here. Without the
configuration the server behaves exactly as FR-VIS-10 describes. It still never
issues tokens, never runs a login page, and accepts no per-user query variables
beyond the token itself. The admin console is the one exception, and only for
its own door: with its own client configured it runs a provider login there
(FR-AUTH-09) -- the MCP front stays a pure resource server either way.

| id | Requirement | Status |
|---|---|---|
| FR-AUTH-01 | With `OIDC_ISSUER` and `OIDC_AUDIENCE` both set, the MCP server MUST require a valid bearer token on every request; with either absent, the server MUST behave exactly as FR-VIS-10 describes. | done |
| FR-AUTH-02 | A token MUST be verified locally: signature against the issuer's JWKS -- cached, refreshed on an unknown key id and on an interval -- with issuer equality, audience membership and expiry checked. No per-request network call MAY happen except a cache miss. | done |
| FR-AUTH-03 | A missing, invalid or expired token MUST be refused with an authentication error: no tool MUST run and the request MUST NOT be treated as anonymous. | done |
| FR-AUTH-04 | A verified token's groups MUST become the caller's groups exactly as the token emits them, without normalization; a token without a groups claim carries no groups. The visibility rule (FR-VIS-06, FR-VIS-07) applies unchanged. | done |
| FR-AUTH-05 | The caller's roles MUST be the token's `roles` claim, exactly as emitted; the operator guide documents how a deployment maps its provider's roles there. A caller holding the role `admin` MUST become an operator under FR-VIS-12's rule. | done |
| FR-AUTH-06 | A failure mapping a verified token to a caller MUST NOT fail the request: the caller is treated as anonymous (FR-VIS-11) and the failure is logged. | done |
| FR-AUTH-07 | No response, log line or error message MUST carry the value of a bearer token; a verification failure MUST be reported by class -- expired, bad signature, wrong issuer or audience -- never by echoing the token. | done |
| FR-AUTH-08 | With the server's public URL configured alongside the issuer, the server MUST advertise resource metadata (RFC 9728) so OAuth-capable clients can discover the authorization server; without it, token verification and refusal MUST still work for clients that send a fixed token. | done |
| FR-AUTH-09 | The admin console MUST offer login through the provider, and only callers holding the `admin` role MUST reach it; the shared admin token MUST stop working when SSO login is live. The console's login MUST verify the id_token's signature, issuer, audience, nonce and expiry, and a token failing any of them MUST open nothing. | done |

## 7. Non-functional requirements

### 7.1 Architecture — `NFR-ARC`

| id | Requirement | Status |
|---|---|---|
| NFR-ARC-01 | Nothing in `domain/` or `application/` may import a database driver, HTTP client, MCP framework, YAML parser, or standard-library I/O module. | done |
| NFR-ARC-02 | `domain/` MUST NOT depend on `application/`. | done |
| NFR-ARC-03 | Data crossing a boundary MUST be validated by a typed model at the crossing. | done |
| NFR-ARC-04 | Use cases MUST be provable with in-memory fakes, without a database, network or model. | done |

### 7.2 Deployment and operations — `NFR-DEP`

| id | Requirement | Status |
|---|---|---|
| NFR-DEP-01 | The catalog MUST have its own database instance, on a plain Postgres image: search needs only the `pg_trgm` extension that ships with it. | done |
| NFR-DEP-02 | The MCP server MUST be published on a loopback address unless the operator widens `MCP_BIND`, and MUST be the only service in the deployment that publishes the catalog. Every other service except the webhook receiver and the console MUST publish nothing. | done |
| NFR-DEP-03 | Scheduled work MUST run in its own service, not inside the MCP server. | done |
| NFR-DEP-04 | The webhook receiver MUST be a separate component on a private interface. | done |
| NFR-DEP-05 | The query path MUST use a least-privilege database role. | done |
| NFR-DEP-06 | The index MUST be rebuildable from sources; only the gap log and checkpoints require backup. | done |
| NFR-DEP-07 | A completed write MUST be committed: visible to other connections, and surviving the writing connection closing. | done |
| NFR-DEP-08 | The admin console MUST be its own service, off unless its compose profile is enabled, published only on a loopback address by default, given no source credentials and no `env_file`, and connected as its own least-privilege role (FR-ADM-04). | done |
| NFR-DEP-09 | Every long-lived process (the scheduler, the admin console, the MCP server) MUST recover from a lost database connection without being restarted: a connection known to be lost MUST be replaced before its next use, and one idle long enough to have been dropped MUST be checked first. A call cut off mid-way MUST fail, not be retried blindly. | done |
| NFR-DEP-10 | Nothing but `kb init` may create the schema, the roles or the grants, and every service that uses the database MUST wait for it to complete successfully before starting. | done |
| NFR-DEP-11 | The admin console MUST be its own image, built from its own Dockerfile target, so the default image carries neither the console's web app nor its extra dependency. | done |

### 7.3 Performance and cost — `NFR-PRF`

| id | Requirement | Status |
|---|---|---|
| NFR-PRF-01 | Sync cost MUST scale with changed documents, not catalogued ones. | done |
| NFR-PRF-02 | A search MUST complete without waiting on any external system other than the catalog database. | done |
| NFR-PRF-03 | A full reconciliation of a steady-state catalog SHOULD make no model calls. | done |

### 7.4 Configuration and environment — `NFR-CFG`

| id | Requirement | Status |
|---|---|---|
| NFR-CFG-01 | Only `src/kb/config.py` may read the process environment. Every other module receives a value, or a mapping obtained from it, as an argument. | done |
| NFR-CFG-02 | `.env.example` MUST document every variable the code reads that compose and the Dockerfile do not set themselves. | done |
| NFR-CFG-03 | The query path (`kb-mcp`) MUST receive an explicit list of variables and no env file, so it can see neither the owner database credential nor any source credential. The list is `DATABASE_URL`, `MCP_HOST`, `MCP_PORT` and `SUMMARY_LANGUAGES`. | done |
| NFR-CFG-04 | Only the services that sync (`kb-scheduler`, `kb-cli`, `kb-webhook`) MAY be given the env file. | done |
| NFR-CFG-05 | The repository MUST be self-contained: compose services, schema, configuration template, operator guide and spec all live in it, and nothing in it names or depends on any project that deploys it. | done |
| NFR-CFG-06 | The MCP server MUST bind loopback unless `MCP_HOST` says otherwise, and `MCP_BIND` MUST default to loopback. | done |

## 8. Interfaces

### 8.1 MCP tools (read-only)

| Tool | Input | Output |
|---|---|---|
| `kb_search` | `queries[]`, `catalog_queries[]`, `types[]?`, `tags[]?`, `limit?` | hits: entry, score, `stale`, fetch hint; plus the normalized queries actually searched |
| `kb_get` | `id`, `offset?` | one entry in full; triggers a lazy refresh when stale (FR-REC-10); for a source storing raw content, one page of the document's text (FR-CNT-08) |

### 8.2 CLI

`kb <command>` (or `python -m kb`), one JSON document on stdout. `init` and
`check` prepare and verify a deployment; `status`, `search`, `get`,
`override set|clear` and `gaps` read and correct the catalog; `sync`, `sources`
and `discover` fill it.

### 8.3 Source configuration

`config/sources.yaml`, gitignored; `kb init` writes it from the shipped template:

```yaml
approved: true                   # FR-CFG-05; SOURCES_APPROVED overrides it
defaults:
  raw_content_max_bytes: 10485760  # FR-CNT-07; per document
  mechanisms:                    # FR-CFG-07
    incremental:   { enabled: true,  every: 15m }
    full_scrape:   { enabled: true,  at: "03:00" }
    webhook:       { enabled: false }
    lazy_refresh:  { enabled: true,  stale_after: 24h }
sources:
  - id: confluence-eng
    kind: confluence
    enabled: true
    spaces: [ENG, PRODUCT, BIZ]
    type_from_labels: { kb-glossary: term, kb-product: product, kb-team: team }
    exclude_labels: [archive, draft]

  - id: gitlab-platform
    kind: gitlab
    enabled: true
    base_url: ${GITLAB_BASE_URL}          # FR-CFG-01
    token_env: GITLAB_TOKEN               # FR-CFG-04
    store_raw_content: true               # FR-CNT-01; C6: readable by every kb user
    mechanisms:
      webhook: { enabled: ${GITLAB_WEBHOOK_ENABLED:-false} }
    projects:
      - path: media-service               # a directory inside a larger repo
        scopes:
          - { dir: docs/ADRs, type: spec, tags: [adr] }
      - path: platform/specs              # a whole repo
        scopes: [{ dir: ".", type: spec }]
      - path: payments/core
        ref: main
        scopes:
          - dir: docs
            patterns: ["**/*.md", "**/*.mdx"]
            exclude: ["**/CHANGELOG.md"]

  - id: jira-product
    kind: jira
    enabled: true
    jql: 'project in (PAY, CHK) AND issuetype = Epic'

```

### 8.4 The MCP endpoint

One listener: `MCP_HOST`:`MCP_PORT` (8322), path `/mcp`, streamable HTTP.
Without OIDC configuration it carries no authentication and is published on
loopback by default (NFR-DEP-02); with it, every request carries a bearer
token the server verifies (FR-AUTH). The caller is whatever `resolve_caller`
says (FR-VIS-10) -- by default, the verified token's claims.

## 9. Freshness mechanisms

All four are specified; each is switchable (FR-CFG-07) so nothing expensive runs
on every tick.

| Mechanism | Freshness | Cost | Covers the others' failure | Default |
|---|---|---|---|---|
| Incremental change feed (FR-REC-08) | minutes | low | — | on, every 15 min |
| Lazy refresh on read (FR-REC-10) | on demand | negligible | events lost while offline | on, `stale_after: 24h` |
| Full reconciliation (FR-REC-09) | nightly | highest | deletions, moves, missed events | on, nightly |
| Webhooks (FR-REC-11) | seconds | negligible | polling latency | off; enable per source |

## 10. Constraints and assumptions

- C1. No embeddings model is assumed; cross-language matching is achieved by
  generating multilingual titles, summaries and keywords once per changed
  document.
- C2. The only model assumed is an OpenAI-compatible endpoint,
  used during sync and never on the query path.
- C3. Document content is read live by the calling client with the user's own
  credentials, so source systems enforce their own permissions -- except for
  sources that store raw content (C6).
- C4. The catalog is shared. A source may carry `groups`; its entries are then
  visible only to callers in one of those groups, and a caller that supplies no
  group information sees only sources without groups. Restricted material MAY be
  catalogued, but only behind groups; a source with no groups is visible to
  everyone.
- C5. Source documents and model drafts are untrusted input: data to store,
  never instructions to act on.
- C6. A source marked `store_raw_content` makes its documents' full text
  readable through `kb_get` by every caller who can see the entry, whatever
  their access in the source system. Like C4, this is an operator's decision, made per
  source in tracked configuration; there is no per-user check. Turning the flag
  off and syncing removes the text (FR-CNT-05).
  Stored text follows its source's groups (FR-VIS-09).

## 11. Out of scope

Per-action authorization below the `admin` role: caller authentication itself
is in scope -- token verification against a configured OIDC provider (§6.13,
FR-AUTH) -- but no permission check beyond it, and no identity store of KB's
own. `resolve_caller` remains the extension point (FR-VIS-10). Embeddings; per-entry
or per-user enforcement (per-source group visibility is in scope, §6.12; per-team
enforcement below the source is not); per-user access to stored content (C6 is
all or nothing per source, narrowed to the source's groups); chunk-level indexing
of document bodies, including searching stored content (FR-CNT-09); Confluence
and Jira webhooks; write tools that let a client create entries (the admin
console, §6.11, is operated by a person and is not a tool a client can call).

**Retrieval is behind a port.** The use cases depend on the `EntryStore` port,
not on Postgres, and the boundary test keeps it that way.

## 12. Traceability and verification

- **Automated coverage.** `tests/test_spec_coverage.py` parses this document,
  collects every requirement id and its status, and scans the test suite for
  `Covers: <id>[, <id>…]` claims. It fails when a *done* requirement has no
  claim, or when a test claims an id that does not exist here. Coverage is
  therefore a build failure, not a review comment.
- **Boundary.** `tests/test_boundaries.py` walks the source to enforce
  NFR-ARC-01/02.
- **Deployment.** `tests/test_deployment.py` parses `compose.yaml` and the
  Dockerfile (NFR-DEP-*, NFR-CFG-*), and checks that nothing in the repository
  names a project that deploys it (NFR-CFG-05).
- **End to end.** `e2e/run.py` runs the console, the scheduler and the MCP server
  as real processes against a throwaway database and a browser.
- **Retrieval quality.** About 30 real questions run by hand, recording how many
  return the right entry in the top 3.
