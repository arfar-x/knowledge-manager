# Data Model: Catalog Core

Domain entities of the catalog core. Storage is owned by capability 007
(`specs/007-storage/data-model.md`); this document describes the entities the
behavior in `spec.md` operates on, their validation, and their state
transitions. Terms follow `specs/glossary.md`.

## Entry

One record describing one source document. It never holds the document's
body; text kept for an opted-in source lives in the separate stored-text
entity below.

| Field | Type | Constraint / default |
|---|---|---|
| `id` | text | Non-empty, no whitespace; deterministic slug derived from the source id and the document's external id. The same document yields the same id from every mechanism and run; two sources cannot collide. |
| `type` | enum | One of `doc`, `spec`, `product`, `system`, `team`, `person`, `term`. |
| `title` | map language → text | Required; non-empty text in at least one language. |
| `location` | Location | Required; see below. |
| `source_id` | text | Non-empty, no whitespace; the configured source (or the reserved `form`) that produced the entry. |
| `external_id` | text or none | The id the source knows the document by (a page id, an issue key, `project:path`). Entry ids are slugs and slugs do not invert, so this is what lets one entry be re-read on its own. |
| `summary` | map language → text | Default empty. |
| `keywords`, `tags`, `aliases` | list of text | Default empty. |
| `owner_team` | text or none | Default none. |
| `audience` | list of text | Default `("all",)`; MUST list at least one value. Informational only — the service never enforces it; visibility is decided by the source's groups and roles (capability 005). |
| `status` | enum or none | `draft`, `approved`, `deprecated`. Declared and overridable, but no search, read or sync behavior keys off it (KD-004). |
| `source_version` | text or none | The source's own version marker (wiki version number, git blob SHA, issue-timestamp). What staleness is judged against. |
| `content_hash` | text | Default empty. Hash of the source content the summary was generated from; the version is part of the content hash. Equal hash means no model call and no write. |
| `created_at`, `updated_at` | timestamp or none | Catalog timestamps. `created_at` never moves after creation. |
| `source_created_at`, `source_updated_at` | timestamp or none | The source's own timestamps, kept separately from the catalog's. |
| `last_seen_at` | timestamp or none | When a run last confirmed the document still exists. |
| `deleted_at` | timestamp or none | Set instead of deleting the row (soft delete). |

**Validation** (all of it lives in the entry model itself, so an invalid
entry is impossible to construct):

- Immutable, and unknown fields are rejected; validation reports every
  problem in one error.
- Entries round-trip through JSON unchanged.
- Reachability: an entry whose document could never be fetched is rejected.
  A location kind with a known fetch tool must carry that tool's reference
  key in `location.ref`; the catalog's own kind (`form`) must carry its
  `record` reference (it is read through `kb_get`); any other kind must
  carry a URL.

## Location

Where the real document lives.

| Field | Type | Constraint |
|---|---|---|
| `kind` | text | Non-empty; names the system (`confluence`, `jira`, `gitlab`, `form`, …). |
| `ref` | map text → text | Default empty; whatever the system needs to fetch the document again (a page id, a project path plus file path, an issue key, a record slug). |
| `url` | text or none | For a human to click. |

## Fetch hint

Derived, never stored. The ready-made next call for reading the document:
the conventional tool name and the argument that takes the entry's
reference, per source kind. A live per-source tool wins when one exists;
when no known tool can read the source but the catalog keeps the text, the
hint names the catalog's own read tool (`kb_get`) with the entry id; when
neither applies there is no hint and the client follows `url`.

## Override

A human correction applied on top of a generated entry. Stored separately
from entries; re-applied after every sync; survives every later sync of
its source. May be recorded before its entry exists.

| Field | Merge rule |
|---|---|
| `entry_id` | The entry it applies to. Applying an override to a different entry is an error, not a silent no-op. |
| `title`, `summary` | Localized: merged per language. A language present in the override replaces that language's text; other languages keep the generated text. |
| `keywords`, `tags`, `aliases`, `audience` | List: replaces wholesale when present; an empty list is a real instruction to clear the field. `None` (unset) means "no opinion". (An empty `audience` is a known defect, KD-001.) |
| `owner_team`, `status` | Scalar: unset means "no opinion", never "clear it". |
| `exclude` | Boolean, default false. Removes the entry from search without changing anything at the source. |
| `note` | Text or none; why, for whoever reads this later. |

## SourceDocument

One item as its source describes it, before the catalog forms an opinion.
The input to reconciliation: source id, external id, title, body, location,
type, version marker, source timestamps, tags, owner team, and kind-specific
extra data. Validated where it crosses the boundary; a source adapter maps,
it does not decide.

## SummaryDraft

Model output for one document: per-language title and summary, keywords,
aliases. Data, never instructions: what comes back from a model endpoint is
parsed, validated and stored, never followed. A draft is only ever a draft
until reconciliation stores it; a manual record's operator-approved summary
takes the draft's place without a model call.

## Gap

One row per search that matched nothing: the query text and when. The only
entity here that records something about the asking side rather than the
catalog side.

## Stored text

One document's text, kept beside its entry only for a source marked
`store_raw_content`, at the source version the entry describes: the entry it
belongs to, the version it was read at, the text, a truncated flag, the
document's original size, and when it was stored. Capped per document
(default 10 MB, at least 1 KB): text over the cap is stored truncated at a
character boundary, marked truncated, with the original size recorded. Its
table, columns and constraints live in capability 007.

## Indexed row

Derived and disposable: the entry merged with its override, normalized for
matching, plus the flags search filters on. Owned by capability 007's data
model; rebuilt from the entry and its override, never patched, and never
containing stored text.

## State transitions

**Entry lifecycle** (all transitions happen through reconciliation, the one
write funnel):

```text
absent ──first seen──▶ present
present ──content changed──▶ present      (re-summarized; created_at kept)
present ──type/tags changed, text same──▶ present   (no model call)
present ──seen, nothing changed──▶ present          (touched: last_seen_at and
                                                     source_version move,
                                                     updated_at does not)
present ──full pass: source no longer yields it──▶ missing   (soft delete,
                                                     reported, never erased;
                                                     stored text removed)
missing ──a later run sees the document again──▶ present     (revived, not
                                                     duplicated)
```

A missing entry leaves search, keeps its row, and is reported. It is served
to a direct read flagged `hidden`, indistinguishable in answer shape from an
id that does not exist only where visibility forbids it (capability 005).

**Override lifecycle**: recorded (before or after the entry exists) →
applied to every read and search of its entry → survives every later sync
→ cleared by the operator, restoring generated text.

**Stored-text lifecycle**: stored when a sync sees a document of a source
with the flag on → refreshed at the entry's new version when content
changes → removed when the entry goes missing, when the source's flag turns
off (any non-dry sync of it purges all its stored text), or when the entry
is removed.

## Text normalization

Any text compared against stored text goes through the same normalization
on both sides — stored rows and queries:

- Persian/Arabic letter variants fold (yeh, kaf, alef forms, teh marbuta).
- Both Arabic-Indic digit ranges fold to ASCII digits.
- Harakat (diacritics) and tatweel are removed.
- A zero-width non-joiner is treated as a word boundary (folded to a space).
- Punctuation and symbols become boundaries; Latin text is casefolded.
- Normalization is idempotent.

Changing the normalizer changes stored data and needs a reindex.