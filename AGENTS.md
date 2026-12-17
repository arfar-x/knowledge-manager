# Agent instructions: Knowledge Manager (`kb`)

A knowledge platform served over MCP: a searchable catalog of what knowledge
exists in an organization, and a derived graph of how it relates. [`README.md`](README.md) covers running it.

**The specs under [`specs/`](specs/) are the source of truth for behavior**, and
[`.specify/memory/constitution.md`](.specify/memory/constitution.md) governs how
they change. Read the relevant capability's `spec.md` before changing anything.
It is not background reading: requirements carry ids, tests claim them, and the
suite fails when the two disagree.

This repository is self-contained. Nothing in it names, assumes or depends on
whatever deploys it, and `tests/test_deployment.py` fails if a parent project's
name creeps in.

## Nothing personal or machine-specific is committed

Only generic, reproducible configuration belongs in this repository. Never commit
usernames or home paths, API keys, tokens or real endpoints, company or account
names, hardware device paths, any company's or person's workflows or board names,
or the names of a company's or person's stack. Examples and defaults use
placeholders (`example.com`, `https://api.openai.com/v1`).

Before every commit, grep the tracked files for personal data and fix any hit:

```bash
git grep -n -i -E "$USER|$HOME|api[_-]?key|token|secret|password|bearer|@[a-z0-9-]+\.[a-z]{2,}" -- . ':!AGENTS.md'
```

The pattern is deliberately broad: this service handles credentials, so
variable names and prose about them (`OPENAI_API_KEY`, `token_env`) match by
design. A hit is a problem only if it is a real value or a real name; those are
what to remove. The model endpoint is configured with the OpenAI-standard
variables (`OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`); docs name no
specific model server or deployment.

## Spec-first workflow

Behavior changes in the specs first, then in code — the full change flow, and
what each change class may skip, is in the
[constitution](.specify/memory/constitution.md):

1. Add or amend the requirement row in the capability's spec under `specs/`
   (`FR-…` / `NFR-…`), status `planned`.
2. Write the test, with a `# Covers: FR-ENT-02, FR-REC-05` line naming the
   requirement(s) it proves.
3. Implement it.
4. Flip the status to `done` in the same change.

Skipping any step fails `tests/test_spec_coverage.py`: a `done` requirement with
no test, a test claiming an id no spec defines, or a `planned` requirement that
quietly has tests are all build failures. Ideas that are not yet requirements
are not kept in the specs; they live in the (gitignored) `.todo` file until
someone decides to build them.

## Setup, run, test

Python 3.12+ with [`uv`](https://docs.astral.sh/uv/); Docker for the database-backed
tests, the end-to-end run and the images. Node 22+ only for `frontend/` and `e2e/`.

```bash
uv sync                          # environment from uv.lock
uv run pytest                    # unit tests; no services
uv run pytest tests/domain       # a subset; `-k <name>` selects by name
uv run kb --help                 # the CLI (also `python -m kb`)
```

Database-backed tests skip unless `TEST_DATABASE_URL` is set:

```bash
docker compose -f compose.test.yaml up -d --wait
TEST_DATABASE_URL=postgresql://postgres:kbtest@127.0.0.1:55432/kb_test uv run pytest
docker compose -f compose.test.yaml down -v
```

Keep the default run service-free: a test that needs a database belongs in
`tests/integration/`.

Front end (the admin console's app) and the end-to-end run:

```bash
(cd frontend && npm ci && npm test && npm run build)   # also `npm run typecheck`
uv run python e2e/run.py          # real scheduler, MCP server and console, in Chromium
```

`e2e/run.py` needs Docker (or `E2E_PG_ADMIN_DSN`) and a Chromium on `PATH`
([`e2e/README.md`](e2e/README.md)); run it after changing how the processes talk
to each other. Set `E2E_ADMIN_PORT` if 8324 is taken.

Run the stack, and build the two images:

```bash
cp .env.example .env             # set POSTGRES_PASSWORD and READER_PASSWORD
docker compose up -d --build
docker build --target server -t knowledge-manager .
docker build --target admin -t knowledge-manager-admin .
```

CI (`.github/workflows/tests.yml`) runs the three jobs above on push to `main`
and on pull requests, and posts each pytest run's results to the run summary
(`ci/junit_summary.py`). There is no linter or formatter configured in this
repository; do not document or invent one.

A new third-party import goes in `pyproject.toml` -- `dependencies` if a process
imports it, the `admin` extra if only the console does -- then `uv lock`. The
default image must stay free of the console's extra.

## Project map

Everything is in this one package; there are no nested `AGENTS.md` files.

- [`README.md`](README.md) -- running it, the layout, the images.
- [`specs/`](specs/) -- the requirements, one directory per capability; the source of truth.
- [`.specify/memory/constitution.md`](.specify/memory/constitution.md) -- the principles and the change flow.
- [`docs/OPERATOR_GUIDE.md`](docs/OPERATOR_GUIDE.md) -- credentials, choosing sources, freshness, the console, troubleshooting.
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) -- every variable and which service sees it.
- [`e2e/README.md`](e2e/README.md) -- what the end-to-end run covers.

## Layout and the dependency rule

```
src/kb/
├── domain/        pure rules: entry, text, identity, ranking, merge, policies, visibility
├── application/   ports/ (protocols) + use_cases/
└── adapters/
    ├── outbound/  postgres_*, the source kinds, llm_summarizer, sources_editor,
    │              form_source, provisioning, sql/ (the schema and the grants)
    └── inbound/   cli, mcp_server, scheduler, webhook, admin/
frontend/          the admin console's React app
```

Dependencies point inward only: `adapters → application → domain`.

- `domain/` and `application/` MUST NOT import psycopg, requests, fastmcp, yaml,
  or a stdlib I/O module. `tests/test_boundaries.py` walks the AST and fails if
  they do.
- pydantic is allowed inside — it is validation, not I/O.
- `domain/` must not import from `application/`.
- Everything that talks to the outside world is a port implementation in
  `adapters/`, constructed only in the composition root (`container.py`).

The point of the layering is that retrieval stays replaceable: search is a use
case over the `EntryStore` port, so a semantic or graph retriever is another
adapter and use case, not a rewrite.

## Configuration

- **`config.py` is the only module that reads the environment**
  (`tests/test_boundaries.py`). Everything else takes a value, or a mapping from
  `process_environment()`, as an argument. One settings class per kind of
  process (`Settings`, `ProvisionSettings`, `WebhookSettings`, `AdminSettings`),
  so each states what it needs.
- **A new variable is five places, and a test fails if you skip the second:**
  `config.py`, [`.env.example`](.env.example) (commented, with what breaks if
  it's wrong), [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md), `compose.yaml`
  if only some roles should see it, and a test.
- **The query path gets an explicit list and no env file; only the roles that
  sync get `env_file: .env`.** Keep it that way -- a source credential
  reachable from the query path is the failure this layout prevents.
- **`sources.yaml` says *what* to catalog; `.env` holds *how to get in*.**
  The file names a credential (`token_env:`), never contains one.

## Conventions

- **Commit messages follow Conventional Commits**: `type(scope): subject`,
  type one of `feat`, `fix`, `docs`, `test`, `chore`, `refactor`, `perf`,
  `build`, `ci`. Do not invent a type, and do not stack two (`a+b` style).
- **Models over dicts at every boundary.** `Entry`, `Location`, `Override`,
  `SourceDocument`, `SummaryDraft` are frozen pydantic models with
  `extra="forbid"`. Data arriving from a source, a model draft, a database row
  or a JSON payload is validated where it crosses, not trusted.
- **An invalid entry must stay impossible to construct.** Validation lives in
  `Entry`'s own validators, not in the caller. In particular an entry whose
  document could never be fetched is rejected — "findable but unreadable" is the
  failure this service exists to prevent.
- **One funnel for writes.** Every freshness mechanism goes through
  `use_cases/reconcile_document.py`. Don't build an `Entry` anywhere else in
  `application/`; a second path is how four mechanisms drift into four
  definitions of an entry.
- **No model on the query path.** `SearchCatalog` takes a store and a clock and
  nothing else, so search keeps working when the model endpoint is down.
  Summarization happens during sync only.
- **Normalize both sides.** Any text compared against stored text goes through
  `domain/text.normalize`. Changing it changes stored data, so it needs a
  reindex — say so in the change.
- **Comments explain why, not what.** The non-obvious calls (ZWNJ folding to a
  space, the version being part of the content hash, ties broken by first
  appearance) carry their reasoning inline. Match that density.

## Adding things

- **A source** is one file in `adapters/outbound/` implementing
  `KnowledgeSource`, plus one entry in `config/sources.yaml`. If `domain/` or
  `application/` needs to change, the port is wrong — fix the port, not the
  layer.
- **A use case** depends on ports only, and gets tested against the in-memory
  fakes in `tests/application/fakes.py`. Extend those fakes rather than reaching
  for a real adapter in a test.
- **A new port** goes in `application/ports/` as a `Protocol`, and its fake must
  satisfy it (`tests/application/test_ports_models.py` asserts this with
  `isinstance`).

## The admin console

`adapters/inbound/admin/` (Starlette) and `frontend/` (React, Vite).

- **It never writes the catalog.** Its database role (`sql/grants_admin.sql`)
  cannot, and a test proves it. Anything that changes entries -- a sync, a
  purge, retiring a source, publishing a manual record -- is a `sync_request`
  row, and `adapters/inbound/scheduler.py` is the one place that carries it
  out. A new console action that wants to write an entry is a new request kind,
  not a new grant.
- **It holds no source credentials** and no response may contain one
  (FR-ADM-15). What it knows about them comes from the scheduler's heartbeat:
  variable names and whether each is set.
- **`config/sources.yaml` stays the only truth.** The console edits it
  through `EditSources` (preview, then apply with the etag), keeping comments
  and `${VAR}` placeholders (`sources_editor.py`, ruamel). `kb_source` and
  `kb_source_revision` are history, not a second configuration.
- **Manual records are the one place the catalog holds an author's words**
  (spec N2). They enter through `FormKnowledgeSource` and `ReconcileDocument`
  like any source; `PresetSummarizer` uses the operator's approved summary
  instead of asking the model again. The reserved source id is `form`.
- Handlers are `async` on purpose: one event-loop thread, one database
  connection. Anything slow that touches no database (a model call) goes to a
  worker thread.
- The front end's tests are `cd frontend && npm test`; it also typechecks and
  builds there.

## Front doors

- **The CLI prints exactly one JSON document and exits 0 for anything handled**,
  errors included, so scripts never have to tell "the tool failed" from "the
  tool reported a failure". A genuine bug still raises.
- **An MCP tool returns a structured error rather than raising.** An exception
  fails the client's whole turn over a search that was only meant to add context.
- **fastmcp takes only a docstring's summary line as a tool's description**, so
  anything a model needs in order to call a tool correctly is passed explicitly
  as `description=`. Per-argument help does come from the docstring's `Args:`
  section. A test asserts both, because this is silent when it regresses.
- **Nothing a model can call may write.** Writes belong to the CLI.
- **Who is asking is not decided in the MCP server.** `build_app` takes a
  `resolve_caller` function; the default is anonymous. Authentication is not
  built yet; when it is, it plugs in there, and everything below the adapter
  already works in terms of a `Caller`.

## Sources

- **A source adapter maps, it does not decide.** It turns whatever an API
  returns into `SourceDocument`s; what happens to them is `reconcile_document`'s
  business, and the cost rules live there.
- **A bad document is skipped and reported, never fatal.** One page without an
  id must not end a run over a 900-page space.
- **Credentials are a read-only service account's, read from the environment
  by `source_factory`** -- never from `sources.yaml`, which carries only the
  *name* of the variable. Sync's account is not a user's: a client reading the
  real page later does so as the user.
- **The summarizer's output is data.** The document went into a prompt; what
  comes back is parsed, validated and stored, never followed.
- **Prefer a marker the source already gives you over an extra request.** A
  GitLab blob SHA comes free with the tree listing and changes exactly when the
  file does; asking the commits API per file would turn one sync into hundreds
  of round trips.
- **Interpolation skips comments.** The config file documents `${VAR}` in its
  own header, and resolving that would break the file it explains.

## Storage

- **The schema is `adapters/outbound/sql/migrations/`, applied by `kb init`.**
  Migrations are append-only once a deployment has one: a shipped file is never
  edited, a change is a new numbered file. Grants are not migrations: they live
  in `sql/grants.sql` and `sql/grants_admin.sql`, are idempotent, and `kb init`
  applies them after the roles exist.
- **Nothing but `kb init` creates roles, schema or grants**, and every service
  waits for it (NFR-DEP-10).
- **`entry.data` holds the whole entry as JSONB**, and only the columns
  something filters or sorts on are promoted out of it. The model owns the
  shape, so a new entry field needs no migration.
- **`entry_search` is derived** — the entry merged with its override,
  normalized. Rebuild it rather than patching it (`_rebuild_search`), so there
  is one definition of what is searchable and it lives in the domain.
- **Kept document text lives in `entry_content`, never in `entry.data`** --
  only for sources marked `store_raw_content` (spec §6.10). Every search loads
  `entry.data`, so text there would be paid for on every query; in its own table
  it is read a page at a time (`substr` in SQL) and only by `kb_get`. Writes go
  through `reconcile_document` like everything else.
- **Ranking stops at the adapter.** It returns one ranked list per query;
  fusing several is the domain's job.
