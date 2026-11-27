# Knowledge Manager -- the knowledge catalog (`kb`)

A searchable record of **what knowledge exists in an organization and exactly
where it lives**, served over [MCP](https://modelcontextprotocol.io). It stores
pointers and multilingual summaries, never document bodies: a client searches the
catalog, then reads the real document live from its source, with the asking
user's own credentials.

It fills and refreshes itself. Point it at Confluence spaces, Jira queries and
GitLab repositories, review what discovery proposes, and the scheduler does the
rest: incremental runs on a cadence, a nightly full pass that catches deletions,
a refresh queue for the entries people actually open, and (optionally) GitLab
push events for seconds-fresh updates. An opt-in admin console shows what ran,
queues syncs, edits the source configuration after an explicit approval and holds
hand-written records for knowledge that lives nowhere else.

The specification is [`docs/SPEC.md`](docs/SPEC.md) and it governs this
repository: every requirement has an id, every implemented one has a test
claiming it, and the suite fails if that stops being true.

## Run it

Docker (the compose file brings its own Postgres).

```bash
cp .env.example .env        # set POSTGRES_PASSWORD and READER_PASSWORD
                            # (openssl rand -hex 24); set OPENAI_* too
docker compose up -d --build
docker compose --profile cli run --rm kb-cli check
```

`docker compose up` runs `kb init` first -- database roles, schema, grants, and
`config/sources.yaml` from a template if you have none -- and starts the MCP
server (`http://127.0.0.1:8322/mcp`) and the scheduler. Then:

```bash
docker compose --profile cli run --rm kb-cli discover --write   # propose sources, disabled
$EDITOR config/sources.yaml                                     # enable the ones that belong
docker compose --profile cli run --rm kb-cli sync --source <id>
docker compose --profile cli run --rm kb-cli status
```

The operator's guide is [`docs/OPERATOR_GUIDE.md`](docs/OPERATOR_GUIDE.md); every
variable is in [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

> **There is no authentication on the MCP endpoint yet.** It is published on
> loopback only, and every caller is anonymous: it sees only sources with no
> `groups:`. Do not widen `MCP_BIND` without something in front of it.

## What it exposes

| Tool | |
|---|---|
| `kb_search` | Find which documents answer a question. Takes the question as written (`queries`) and rewritten in the catalog's language (`catalog_queries`); returns hits with a `fetch` field naming the call that reads the real document |
| `kb_get` | Everything the catalog knows about one entry, and — for a source that opts in to keeping text — the document itself, page by page |

Both are read-only. The `kb` CLI (`init`, `check`, `status`, `search`, `get`,
`sync`, `sources`, `discover`, `override`, `gaps`) prints one JSON document per
command.

## Develop

Python 3.12+, [`uv`](https://docs.astral.sh/uv/). The environment is built from
`uv.lock`:

```bash
uv sync
uv run pytest                      # no services needed; well under a second
```

The Postgres-backed tests skip unless they have a database. Give them a
throwaway one:

```bash
docker compose -f compose.test.yaml up -d --wait
TEST_DATABASE_URL=postgresql://postgres:kbtest@127.0.0.1:55432/kb_test uv run pytest
docker compose -f compose.test.yaml down
```

`e2e/run.py` runs the console, the scheduler and the MCP server as real
processes against a throwaway database and a browser (see
[`e2e/README.md`](e2e/README.md)); it is not part of `pytest`.

## Layout

```
src/kb/
  domain/          pure rules: entries, text normalization, ranking, merging, visibility
  application/     use cases + ports (Protocols); no I/O
  adapters/
    outbound/      Postgres, the source kinds, the summarizer, source-file editing, `kb init`
    inbound/       cli, mcp_server, scheduler, webhook, admin/ (the console's API)
  resources/       the sources.yaml template
frontend/          the admin console's web app (built into its own image only)
docs/              SPEC.md, OPERATOR_GUIDE.md, CONFIGURATION.md
tests/  e2e/       unit + integration tests; the end-to-end run
compose.yaml  compose.test.yaml  Dockerfile  .env.example
```

Dependencies point inward only -- `adapters → application → domain` -- and a test
(`tests/test_boundaries.py`) fails if `domain/` or `application/` imports a
database driver, HTTP client or anything that does I/O. That split is what lets a
new retriever or source be added beside the existing ones without touching the
rules. [`AGENTS.md`](AGENTS.md) has the conventions for working in it.

## Images

One Dockerfile, two targets, one environment resolved from `uv.lock`:

- `kb` — the MCP server, scheduler, webhook receiver and CLI. No Node toolchain.
- `kb-admin` — the same plus the admin console's web app and its one extra
  dependency. Built only when you start the `admin` profile.
