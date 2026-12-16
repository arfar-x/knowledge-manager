# Implementation Plan: Front Doors

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/003-front-doors/spec.md`

## Summary

Two inbound adapters over the same use cases. The CLI is a thin argument
parser plus one JSON printer: every command is a handled outcome, printed as
one document, exit 0. The MCP server wraps the search and read use cases as
two read-only tools with explicitly-passed descriptions and structured
errors. Neither door decides anything the use cases do not; both are
composition-root wiring.

## Technical Context

**Language/Version**: Python 3.12+

**Primary Dependencies**: `fastmcp` (MCP server and tools — declared,
constructed only in the composition root; nothing it imports may appear in
`domain/` or `application/`), the standard library's `argparse` (CLI).

**Storage**: None directly — the CLI and the MCP server call the same
use cases the scheduler does, over the entry store port.

**Testing**: pytest. CLI: run the command function and parse its stdout as
JSON. MCP: call the tools through the server's test client; one test asserts
both description properties (explicit description, per-argument `Args:`
help) because the failure is silent.

**Target Platform**: The CLI runs anywhere Python does; the MCP listener is
a long-lived process bound to `MCP_HOST`:`MCP_PORT` (default loopback,
8322).

**Project Type**: Two inbound adapters over shared use cases.

**Performance Goals**: The MCP tools inherit the query path's goals
(NFR-PRF-02: the catalog database is the only system waited on).

**Constraints**: The framework takes only a docstring's summary line as a
tool's description (FR-MCP-02's explicit-description rule exists for that).
Nothing a model can call may write (writes belong to the CLI).

**Scale/Scope**: Two tools; a dozen commands. No measured scale.

## Constitution Check

- **I. Dependencies point inward only**: fastmcp lives in the adapter; the
  boundary test forbids it inside `domain/` and `application/`. Holds.
- **IX. Nothing a Model Can Call Writes the Catalog**: the MCP server
  exposes no write tool; every write is a CLI command. Holds.
- **X. The CLI Speaks One JSON Document**: one document per invocation,
  exit 0 for anything handled. Holds.
- **XI. The MCP Server Never Raises at the Client**: structured errors
  instead of exceptions (FR-MCP-03). Holds.
- **III. Validate at every boundary**: tool arguments are validated by the
  use cases' models; a blank `catalog_queries` is refused with a structured
  `bad_argument` error (FR-MCP-05). Holds.

Caller resolution is pluggable by design, outside the principles:
`build_app` takes a `resolve_caller` function and defaults to anonymous;
authentication (capability 005) plugs in there (FR-MCP-04).

## Project Structure

### Documentation (this feature)

```text
specs/003-front-doors/
├── spec.md
├── plan.md                  # This file
└── contracts/
    ├── cli.md               # every command, its arguments, exit codes
    └── mcp-tools.md         # the two tools and the error shape
```

### Source Code (repository root)

```text
src/kb/
├── adapters/inbound/
│   ├── cli.py               # argparse + one JSON document per invocation
│   └── mcp_server.py        # build_app(resolve_caller=...), the two tools
└── __main__.py              # `python -m kb` entry point

tests/
├── adapters/                # CLI tests parse stdout as JSON
└── test_mcp_descriptions.py # the silent-regression assertions (FR-MCP-02)
```

**Structure Decision**: One module per door; both are thin by rule — any
decision found here belongs in a use case instead.

## Complexity Tracking

None. Neither door bends a principle; the one accepted bend (argument-parser
errors exit 2 outside the JSON contract, KD-001) is argparse's own behavior,
not a deviation in this code.