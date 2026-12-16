# Implementation Plan: Scheduling

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/004-scheduling/spec.md`

## Summary

The scheduler is a thin loop around three pieces that all live elsewhere:
the pure due-decision (`use_cases/schedule.py` — configuration, last-run
times, clock in, jobs out), the run use cases (capability 002's sync, the
purge and retire paths, the refresh drain), and the run-record/heartbeat
ports. The loop ticks every 10 seconds, starts a heartbeat thread, closes
interrupted runs at startup, seeds last-run times from recorded runs, serves
queued requests, and publishes manual-record publication — recording every
failure instead of raising at the loop boundary.

## Technical Context

**Language/Version**: Python 3.12+

**Primary Dependencies**: pydantic (the state and job models); the standard
library's `threading` for the heartbeat thread only.

**Storage**: Run records, the request queue, the heartbeat and visibility
rows in Postgres (schemas owned by capability 007).

**Testing**: pytest. The due decision is proven as a pure function — no
sleeping, no database (FR-SCH-02); the loop itself is driven by injecting
the clock and fakes.

**Target Platform**: Linux server; one long-lived process (`kb-scheduler`
compose service, NFR-DEP-03).

**Project Type**: Inbound adapter (the scheduler) over use cases and ports.

**Performance Goals**: A tick decides in milliseconds; runs are the slow
part and are bounded per source (one running key per source).

**Constraints**: Constitution XIV — record failures, do not raise them at
loop boundaries. Constitution V — the scheduler is where console requests
become catalog writes; nowhere else.

**Scale/Scope**: One process, one tick thread plus one heartbeat thread.
`TICK_SECONDS = 10`.

## Constitution Check

- **I. Dependencies point inward only**: the due decision is a use case;
  the adapter holds threads and ports only. Holds.
- **IV. One funnel for writes**: every run the scheduler starts goes through
  the same sync/purge/retire use cases the CLI uses. Holds.
- **V. The Console Never Writes the Catalog**: the console's asks arrive as
  request rows; the scheduler is the one place that carries them out
  (FR-SCH-11). Holds.
- **XIV. Record Failures; Do Not Raise Them at Loop Boundaries**: a failed
  source is recorded on its run; a failed heartbeat write is logged; a
  failed request is closed `failed` with its errors. Holds.

## Project Structure

### Documentation (this feature)

```text
specs/004-scheduling/
├── spec.md
└── plan.md                  # This file
```

### Source Code (repository root)

```text
src/kb/
├── application/
│   ├── ports/               # RunLog, SyncQueue, Heartbeat protocols
│   └── use_cases/
│       └── schedule.py      # due() / next-due: the pure decision
└── adapters/
    ├── inbound/scheduler.py # the loop: tick, requests, heartbeat, startup
    └── outbound/            # postgres_runs, postgres_sync_queue, heartbeat

tests/
├── application/             # the pure decision, table-driven
└── adapters/                # the loop over fakes with an injected clock
```

**Structure Decision**: Decision and execution are separate modules on
purpose — a scheduler that mixes "is it time yet?" into sleeping can only be
tested by waiting, and a scheduling bug then takes a day to reproduce.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| Constitution-adjacent: startup closes every `running` run regardless of age or owner (KD-003) | A crashed scheduler's runs would otherwise stay `running` forever, and the cross-process guard would block those sources permanently. | Owner-stamped runs with age-based closing would be the cleaner fix; the current behavior is safe only under the one-scheduler assumption recorded in the spec. |