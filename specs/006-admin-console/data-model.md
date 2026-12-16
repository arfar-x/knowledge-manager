# Data Model: Admin Console

The console's own entities: the manual records it authors, the sessions that
admit operators, the two-step source-edit payloads, and the revision history.
The database tables' full DDL is owned by capability 007; this document
describes what the console writes and reads. Terms follow
`specs/glossary.md`.

## Manual record

The one place the catalog holds an author's words (the design's N2). Each
record becomes an entry of the reserved `form` source through the same
reconciliation funnel as every other source.

| Field | Type | Notes |
|---|---|---|
| `slug` | text | The record's identity; becomes part of the entry id. |
| `title` | map language → text | Per configured language. |
| `body` | text | The record's content. Its text is always kept (the source keeps text), so what agents read is what was saved — bounded by the stored-text cap (FR-ADM-18). |
| `type` | text | Entry type, default `doc`. |
| `tags`, `keywords`, `aliases` | list of text | Default empty. |
| `owner_team` | text or none | — |
| `summary` | map language → text | What the operator approved the entry should say, per language. A record is never summarized behind the operator's back: the model is asked only when they press the button (FR-ADM-13), and what they keep is stored here. |
| `revision` | integer | The document's version; moves on every save, including one that only changes the summary — which is what makes the content-hash gate publish it. Also the concurrency token: saving a record saved by someone else since the editor opened it is refused (FR-ADM-19). |
| `created_at`, `updated_at` | timestamp | Catalog stamps. |

The editor's contract (FR-ADM-21): the summary, in every configured language,
sits directly under the control that drafts one on demand, and a published
record shows the summary the catalog currently serves — so what agents are
told can be compared with what is about to be saved.

## Session

How a request is admitted.

| Form | When live | Carries |
|---|---|---|
| Shared-token cookie | SSO off | A signature over the shared admin token — so the cookie stops working when the token changes (FR-ADM-02). |
| SSO session cookie | SSO on | Signed with the console's own secret; the shared token is neither a valid bearer nor a valid cookie key any more (FR-AUTH-09). |

Both are signed, `HttpOnly`, `SameSite=Strict`. The SSO flow's transient
state (PKCE verifier, nonce, redirect target) rides a separate short-lived
signed cookie (`SameSite=lax`, 10-minute life) because the provider's
redirect back is cross-site. Admission: the shared token when SSO is off;
only the `admin` role when SSO is live (FR-AUTH-09). Repeated failed logins
are slowed down by a bounded per-client failure window (FR-ADM-02).

## Source change (the two-step edit)

The payload of FR-CFG-10's flow, validated with the scheduler's own models:

- **Preview**: the edited file's text in, validated out — a readable diff,
  warnings, and a fingerprint of the file as previewed.
- **Apply**: the change plus the preview's fingerprint plus explicit
  confirmation. A file that changed since the preview refuses the apply.
- The edit preserves comments and `${VAR}` placeholders, never writes a
  resolved value, and refuses a literal credential where a variable name is
  expected (FR-CFG-11); a new `${VAR}` is judged by FR-CFG-14's rules before
  it may be written.

## Revision record

One row per configuration change — console or hand — recording what, when,
who, before and after, the diff, and the after-hash (FR-CFG-12). Actions:
create, update, delete, settings, and `file` for a change made outside the
console. The database copy of the sources is history, never a second
configuration: the file is what the scheduler reads.

## What the console reads, never writes

- **Run records, the heartbeat, the request queue, the gap log, the
  visibility rows, entries and overrides**: read for the overview, schedules,
  runs, issues and gaps views (FR-ADM-05..07, FR-ADM-10). Its database role
  can read everything (FR-ADM-04).
- **The scheduler's heartbeat** is the console's only window into source
  credentials: variable names and whether each is set, never a value
  (FR-ADM-15, FR-SCH-12).

## State transitions

**Record lifecycle**: created (draft, unpublished) → saved (queues the
publish sync; the scheduler publishes it through the funnel) → edited (each
save moves `revision`, republishes) → deleted (queues a full pass; the next
full pass soft-deletes its entry — FR-SRC-07).

**Request lifecycle**: queued → (running → done/failed) or cancelled before
it starts; the console reads progress from the run the request produced
(FR-ADM-08, FR-SCH-11).