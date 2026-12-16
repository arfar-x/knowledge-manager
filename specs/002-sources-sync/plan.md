# Implementation Plan: Sources and Sync

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/002-sources-sync/spec.md`

## Summary

One adapter per source kind turns whatever an API returns into validated
source documents; the run use case walks a source through the single
reconciliation funnel, in incremental or full mode, dry-run or forced, and
reports counters, rejected documents and the checkpoint a successful run
ends on. The configuration file is read through one loader — interpolation,
approval switch, model validation — that the scheduler, the CLI, discovery
and the console's preview all share, so a proposed edit is checked with
exactly the rules the scheduler will apply to it.

## Technical Context

**Language/Version**: Python 3.12+

**Primary Dependencies**: `requests` (source APIs), `PyYAML` (loading),
`ruamel.yaml` (round-trip editing that preserves comments and `${VAR}`
placeholders — declared in the `admin` extra because only the console
edits), `pydantic` (validation).

**Storage**: Source checkpoints, run records and configuration revisions in
Postgres (schemas owned by capability 007); the configuration file itself on
disk.

**Testing**: pytest with in-memory fakes for the use cases; source adapters
tested against recorded responses; the loader tested for interpolation,
renamed keys, per-source-only refusals and every validation error's wording.

**Target Platform**: Linux server; the scheduler, the CLI and the console's
preview all load the same file through the same loader.

**Project Type**: Adapter library plus one run use case, consumed by the
scheduler (capability 004), the CLI (capability 003) and the console
(capability 006).

**Performance Goals**: NFR-PRF-01 — sync cost scales with changed documents
(the content-hash gate and the per-source checkpoint); NFR-PRF-03 — a full
reconciliation of a steady-state catalog makes no model calls.

**Constraints**: The repository names no deployed stack (NFR-CFG-05); the
adapter vocabulary is generic (`base_url`, `token_env`, JQL, CQL). A bad
document is skipped and reported, never fatal.

**Scale/Scope**: One run per source per cadence; listings are paged (100
items per page for the repository tree). No measured ceiling is recorded in
the repository.

## Constitution Check

- **I. Dependencies point inward only**: adapters live in `adapters/outbound/`
  and are constructed only in the composition root. Adding a source touches
  one adapter file and one configuration entry (FR-SRC-06); no source name
  reaches `domain/` or `application/` except the fetch-hint map, which is a
  deliberate decision point. Holds.
- **II. One reader of the environment**: the loader receives its environment
  as a mapping from the configuration module; it reads no variables itself.
  Holds.
- **III. Validate at every boundary**: the configuration is a frozen pydantic
  model rejecting unknown fields; source documents are validated where they
  cross. Two tracked deviations — invalid classification values raising
  mid-listing (KD-002) and rejected documents counting as absent in a full
  pass (KD-003) — are recorded in Complexity Tracking.
- **XIII. Credentials are named, never written**: `token_env` carries the
  variable's name and refuses anything not shaped like one; resolved secrets
  are redacted from logs and errors. Holds.

## Project Structure

### Documentation (this feature)

```text
specs/002-sources-sync/
├── spec.md
├── plan.md                  # This file
├── data-model.md
└── contracts/
    └── sources-yaml.md      # The configuration file's contract
```

### Source Code (repository root)

```text
src/kb/
├── adapters/outbound/
│   ├── confluence_source.py   # spaces, labels → types
│   ├── jira_source.py         # JQL selection
│   ├── gitlab_source.py       # projects, scopes, blob-SHA versions
│   ├── form_source.py         # the built-in manual-records source
│   ├── discovery.py           # proposes disabled candidates
│   ├── sources_config.py      # the one loader: interpolation, validation
│   ├── sources_file.py        # read-back-verified writes
│   └── sources_editor.py      # round-trip editing (admin extra)
├── application/
│   ├── ports/                 # KnowledgeSource, summarizer protocol
│   └── use_cases/
│       ├── sync_source.py     # the run: incremental/full, counters
│       └── llm_summarizer.py  # compatibility check, draft parsing
└── resources/sources.yaml.example  # the shipped template

tests/
├── adapters/                # loader, editor, discovery, adapters
└── application/             # run use case over fakes
```

**Structure Decision**: One file per source kind plus the shared loader, as
AGENTS.md's "adding things" rule requires.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| Constitution III: an invalid `type_from_labels` value or scope `type` raises mid-listing and fails the whole run (KD-002) | The classification maps are applied where documents are mapped; the per-document guard wraps reconciliation, not listing. | Validating the maps at configuration load would be the cleaner fix — it is the scheduled correction. |
| Constitution III: a rejected document counts as absent in a full pass and its entry is soft-deleted (KD-003) | The missing computation is "live entries the listing did not confirm"; rejected documents are simply not in the confirmed set. | Excluding rejected documents from the missing computation is a small, contained fix — the scheduled correction. |