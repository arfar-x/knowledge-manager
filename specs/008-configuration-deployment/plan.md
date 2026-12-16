# Implementation Plan: Configuration and Deployment

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/008-configuration-deployment/spec.md`

## Summary

One configuration module reads the environment — one settings class per kind
of process, so each states what it needs — and everything else receives
values as arguments. The deployment is a compose file with one service per
process role (profiles gate the optional ones), two image targets from one
Dockerfile, and a deployment guard that keeps the repository self-contained.
The query path's explicit environment list and the console's credential-free
hand are the two rules the layout exists to enforce.

## Technical Context

**Language/Version**: Python 3.12+; Node 22+ for the frontend build only.

**Primary Dependencies**: none new — pydantic-settings-style reading is
hand-rolled in the configuration module (it is the one module allowed to
touch `os.environ`). Docker/compose for the deployment.

**Storage**: The env file (`.env`, gitignored) holds *how to get in*;
`sources.yaml` holds *what to catalog* and names credentials by variable,
never contains one.

**Testing**: pytest. The boundaries test proves the one-reader rule and the
layering; the deployment test proves the required files exist and fails on a
parent project's name; a test proves `.env.example` covers every variable
the code reads that compose and the Dockerfile do not set.

**Target Platform**: Linux server; compose on a single host; two images
(`knowledge-manager`, `knowledge-manager-admin`).

**Project Type**: Deployment layout plus the configuration module.

**Performance Goals**: None owned here; the loopback defaults and health
checks keep the published surfaces minimal.

**Constraints**: Constitution II (one reader of the environment). NFR-CFG-05
(self-contained; the guard's vocabulary rule is part of every change's
acceptance). No CI, linter or formatter is configured — the test suite is
the gate, and the repository documents no others.

**Scale/Scope**: Seven compose services (five always-on or gated by default,
CLI/webhook/console by profile), two images.

## Constitution Check

- **II. One Reader of the Environment (NON-NEGOTIABLE)**: only the
  configuration module reads `os.environ`; the boundaries test proves it.
  Holds.
- **V. The Console Never Writes the Catalog**: the deployment enforces its
  half — no env file, no source credentials, its own least-privilege role,
  its own image. Holds.
- **XIII. Credentials Are Named, Never Written**: the env file is gitignored;
  compose interpolates secrets at deploy time; the example file documents
  names, never values. Holds.

## Project Structure

### Documentation (this feature)

```text
specs/008-configuration-deployment/
├── spec.md
└── plan.md                  # This file
```

### Source and deployment files (repository root)

```text
src/kb/config.py             # the one reader; one class per process kind
.env.example                 # every variable, commented, with what breaks
compose.yaml                 # services, profiles, env lists, loopback defaults
compose.test.yaml            # the test database
Dockerfile                   # targets: web (build), base, server, admin
tests/test_boundaries.py     # the one-reader rule, the layering
tests/test_deployment.py     # required files; the self-contained guard
docs/CONFIGURATION.md        # every variable and which service sees it
```

**Structure Decision**: The deployment layout is the artifact; the
configuration module is its only code.

## Complexity Tracking

None. The layout's only bends are recorded in the spec as accepted defects:
the stale literal list in NFR-CFG-03 (KD-001), the `SOURCES_FILE` default
that differs from every compose service's explicit path (KD-002), and the
half-enforced five-places rule (KD-003).