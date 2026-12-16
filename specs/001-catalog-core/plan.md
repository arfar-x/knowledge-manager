# Implementation Plan: Catalog Core

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/001-catalog-core/spec.md`

## Summary

The catalog core is the pure heart of the service: the entry model with its
own validation, text normalization, ranked multi-query search over a store
port, the single reconciliation funnel every freshness mechanism passes
through, override application, and opt-in stored text. Everything that talks
to the outside world sits behind ports in the adapters layer; the query path
never calls a model.

## Technical Context

**Language/Version**: Python 3.12+

**Primary Dependencies**: pydantic (boundary models and validation — allowed
inside every layer because it is validation, not I/O). No other third-party
dependency in `domain/` or `application/`.

**Storage**: None directly. The store is a port (`EntryStore`); the Postgres
implementation and its schema are owned by capability 007.

**Testing**: pytest. Use cases are proven against the in-memory fakes in
`tests/application/fakes.py` — no database, network or model (NFR-ARC-04).
The layering rule is enforced by an AST walk over the source
(`tests/test_boundaries.py`).

**Target Platform**: Linux server; the core runs inside the MCP server, the
scheduler and the CLI processes.

**Project Type**: Library at the core, consumed by service processes (see
capability 008).

**Performance Goals**: A search waits on nothing but the catalog database
(NFR-PRF-02); sync cost scales with changed documents (NFR-PRF-01, owned by
capability 002's spec).

**Constraints**: No embeddings model and no dedicated retrieval service —
cross-language matching comes from multilingual titles, summaries and
keywords generated once per changed document (constraint C1). The only model
assumed is an OpenAI-compatible endpoint used during sync, never on the query
path (C2).

**Scale/Scope**: Organizational catalogs. No measured volume is recorded in
the repository; retrieval quality was checked with about 30 real questions
run by hand, recording how many return the right entry in the top 3.

## Constitution Check

- **I. Dependencies point inward only**: `domain/` and `application/` import
  no I/O; pydantic only. Holds — enforced by the boundary test.
- **III. Validate at every boundary**: the entry model makes an invalid entry
  impossible to construct; `SourceDocument` and `SummaryDraft` are validated
  where they cross. One tracked deviation: the override-merge path can produce
  an effective entry the model would reject (KD-001, scheduled for
  correction) — recorded in Complexity Tracking below.
- **IV. One funnel for writes**: every freshness mechanism goes through the
  reconciliation use case; no other application code builds an entry. Holds.
- **VI. No model on the query path**: search takes a store and a clock and
  nothing else. Holds.
- **VII. Normalize both sides**: stored text and queries go through the same
  normalizer. One convention bend (the `tags` column storing raw tags) is
  tracked in capability 007's Complexity Tracking.

## Project Structure

### Documentation (this feature)

```text
specs/001-catalog-core/
├── spec.md          # This capability's behavior
├── plan.md          # This file
└── data-model.md    # Entities, validation, state transitions
```

### Source Code (repository root)

```text
src/kb/
├── domain/          # entry, text, merge, ranking, policies (pure rules)
├── application/
│   ├── ports/       # EntryStore, Clock, summarizer protocol
│   └── use_cases/   # search_catalog, get_entry, reconcile_document,
│                    # refresh_entries (queue side)
└── adapters/outbound/   # postgres_store.py (the EntryStore implementation;
                         # schema owned by 007)

tests/
├── application/     # use-case tests over the in-memory fakes
├── domain/          # pure-rule tests
└── test_boundaries.py  # the AST walk enforcing Constitution I
```

**Structure Decision**: Single package, layers by directory; the dependency
rule (`adapters → application → domain`) is the structure.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| Constitution III: the override merge can produce an effective entry the entry model would reject (`audience` emptied by an override, KD-001) | The merge re-uses the validated entry rather than re-running validation, which is what makes overrides cheap and what keeps every other field safe; `audience` is the one list field an empty value can invalidate. | Re-validating on every merged read would put model validation on the hot path for a defect that only fires on one field an operator can be refused at record time. Fix scheduled: refuse the empty-list override where it is recorded. |