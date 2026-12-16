# Data Model: Sources and Sync

The parsed source configuration, the per-source cursors a sync leaves behind,
and the records a run produces. The file contract itself is
[contracts/sources-yaml.md](contracts/sources-yaml.md); the tables that
store checkpoints, runs and revisions are owned by capability 007. Terms
follow `specs/glossary.md`.

## Parsed configuration

The file is read, interpolated and parsed into one validated object:

| Entity | Fields | Rules |
|---|---|---|
| **Source configuration** | `approved` (boolean, default true), `approved_from` (`default` / `file` / `environment`), `defaults`, `sources` | The environment switch wins and its use is recorded; unknown keys are rejected everywhere. |
| **Defaults** | `mechanisms`, `raw_content_max_bytes` (default 10 MB, at least 1 KB) | Per-source-only settings (`groups`, `roles`, `store_raw_content`) are refused here by name. |
| **Mechanism switches** (one per mechanism: `incremental`, `full_scrape`, `webhook`, `lazy_refresh`) | `enabled`, `every`, `at`, `stale_after` — all optional | A source's block wins field by field over the defaults, so overriding one switch does not reset the rest. Durations are `number + unit` (`s`, `m`, `h`, `d`); empty falls back, unparseable fails. Times of day are `HH:MM`. |
| **Source** (common) | `id`, `enabled` (default false), `mechanisms`, `store_raw_content` (default false), `groups`, `roles`, `raw_content_max_bytes` | Id is a usable slug, reserved against `form` case-insensitively, unique case-insensitively across sources. Group and role names follow FR-VIS-02's shape rules, no duplicates. |
| **Confluence source** | `spaces`, `type_from_labels` (label → entry type), `exclude_labels` | See the contract for field rules. |
| **Jira source** | `jql` (non-empty) | — |
| **GitLab source** | `base_url`, `token_env` (variable-name shaped, default `GITLAB_TOKEN`), `projects` | — |
| **Project** | `path` (non-empty), `ref` (optional), `scopes` (default: one whole-repo scope) | — |
| **Scope** | `dir` (default `"."`), `patterns` (default `["**/*.md"]`), `exclude`, `type` (optional), `tags` | Inherited by every entry found beneath. |

Every model is frozen and rejects unknown fields. Validation reports every
problem in one error, naming the file and the line where the loader knows
it.

## Derived views of the configuration

- **Enabled sources**: the configured sources with `enabled` true.
- **Effective mechanisms** per source: defaults merged with the source's own
  block.
- **Content policy** per source: whether the source keeps text, and the byte
  cap (source value if set, else the deployment default).
- **Visibility map**: every configured source — enabled or not, so switching
  a source off never exposes it — to its groups and roles; consumed by
  capability 005.

## Checkpoint

The per-source cursor marking what an incremental run has seen. Opaque to
everything but the source adapter that wrote it: a timestamp string for the
wiki and the issue tracker, a JSON map of per-project head commit SHAs for
the repository. Stored per source; advanced only after a successful run
(FR-REC-08). A dry run does not advance it.

Known behavior of the cursor values as built:

- The wiki and issue-tracker cursors are the adapter's clock at the end of
  the run, formatted to the minute, in the host's local time and without a
  timezone — see capability 004's known defects.
- The repository cursor is the current head of each configured project, as
  of the end of the run.
- The manual-records source has no cursor: every pass is a full pass.

## Rejected document

One entry per document a run could not turn into an entry: which document,
and why. Recorded on the run (capability 004); the document is skipped,
never fatal to the run. A rejected document is not counted as seen — which
is what makes it count as absent in a full pass (a known defect, see the
spec).

## Source adapter

One adapter per source kind, plus the built-in manual-records source. An
adapter maps; it does not decide: it turns whatever an API returns into
source documents (capability 001's entity), and what happens to them is
reconciliation's business. Each adapter answers three questions:

- **What changed since this cursor?** (incremental listing)
- **What is everything?** (full listing)
- **Fetch this one document again** (the on-demand read a lazy refresh uses)

and reports the cursor a successful run should end on. Adding a source
requires only one adapter and one configuration entry (FR-SRC-06): no
source's name appears in the domain or application layers, with one
deliberate exception — the fetch-hint map in the entry model, where adding
a kind means naming a tool a client can call.

## Summarizer input and output

The summarizer takes one document's text and returns a summary draft
(capability 001's entity): per-language title and summary, keywords,
aliases. Its output is data: parsed, validated and stored, never followed.
For the manual-records source the operator's approved summary takes the
draft's place and no model call is made. The endpoint is an
OpenAI-compatible base URL, normalized on the way in (a trailing
`/chat/completions` or slash is accepted and stripped); compatibility is
verified against the running endpoint, not assumed (FR-CFG-08, FR-CFG-09).

## Relationships

```text
Source configuration 1──* Source
Source 1──0..1 Checkpoint (advanced per successful run)
Source 1──* Source document (mapped by the adapter)
Source document 1──1 Reconcile (capability 001) ──▶ Entry
Run 1──0..* Rejected document
Source configuration 1──1 Content policy per source
```