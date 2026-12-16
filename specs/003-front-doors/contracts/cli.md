# Contract: The CLI

`kb <command>` (or `python -m kb`). The operator's door.

## Output rules (FR-CLI-01, FR-CLI-03)

- Every invocation prints **exactly one JSON document** to stdout — success
  or failure alike — and **exits 0 for any handled outcome**, including a
  reported error, so scripts never have to tell "the tool failed" from "the
  tool reported a failure".
- Human-facing output goes to stderr. A genuine bug still raises.
- A failure the operator can act on (no database, a malformed argument) is
  reported as a structured error naming what failed, never as a traceback.
- Argument-parser usage errors are the exception: an unknown command or
  argument exits 2 with usage text on stderr, before any JSON document
  exists (a known defect, see the spec).

## Commands

| Command | Arguments | What it does |
|---|---|---|
| `search` | `--query TEXT` (repeatable, required); `--type` (repeatable, one of the entry types); `--tag TAG` (repeatable); `--limit` (any integer, unbounded) | Ranked hits, several phrasings fused. The query help tells the operator to pass the question in the user's language and the key terms in the other one. |
| `get` | `--id` (required); `--offset` (default 0) | One entry in full; `--offset` starts reading a kept document's text at its `next_offset`. |
| `override set` | `--id` (required); `--title LANG=TEXT` (repeatable); `--summary LANG=TEXT` (repeatable); `--keyword WORD` (repeatable, replaces generated keywords entirely); `--tag TAG` (repeatable, replaces generated tags entirely); `--owner-team`; `--exclude` (flag); `--note TEXT` | Records a human correction (capability 001). |
| `override clear` | `--id` (required) | Removes an override, restoring generated text. |
| `gaps` | `--limit` (default 20) | Searches that found nothing, most frequent first. |
| `sync` | `--source ID` (required); `--mode full\|incremental` (default **full**); `--dry-run` (flag); `--force` (flag) | Brings one source in line with the catalog. A dry run reads and reports, writes nothing, summarizes nothing, and does not advance the checkpoint; `--force` re-summarizes every document the run sees (FR-REC-12). Recorded like a scheduled run, with trigger `cli` (FR-CLI-06). |
| `sources` | — | The configured sources, and whether each is enabled. |
| `discover` | `--write` (flag) | Proposes sources from what the connected systems contain; with `--write`, appends the candidates to the configuration file, disabled, for review. Without it, they are only printed (FR-CFG-06). |
| `check` | — | Reports whether each dependency is actually usable — the database, the summarizer endpoint, the source configuration — and names the one that is not (FR-CLI-05). |
| `init` | — | Prepares a deployment: database roles, schema, grants, and the source configuration file if it is missing. Idempotent; run on every upgrade. Its behavior is owned by capability 007 (FR-INI-01..06). |
| `status` | — | What the catalog contains and whether it looks healthy: entry counts by source and type, soft-deleted count, override count, the applied migrations, and the recorded gaps — so "is this thing working" is answerable without SQL (FR-CLI-04). |

## Exit codes

| Situation | Exit | stdout |
|---|---|---|
| Any handled outcome, including a reported error | 0 | One JSON document |
| Unknown command or argument | 2 | Nothing; usage text on stderr |
| A genuine bug | Non-zero (raises) | Nothing guaranteed |