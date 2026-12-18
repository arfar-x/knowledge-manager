# End-to-end run

One script that starts the admin console, the scheduler and the MCP server as real
processes against a throwaway Postgres database, drives the console in Chromium,
and checks what a browser cannot: the database, the sources file, and what an
agent gets back from `kb_search` / `kb_get` / `kb_entity` / `kb_related`.

The database is the run's own: it starts a container and removes it afterwards,
so a fresh checkout needs one command and no database of its own. Point
`E2E_PG_ADMIN_DSN` at a Postgres you already have and it uses that instead,
touching nothing on the way out.

Only two things are stand-ins, both in this directory: a Confluence look-alike
(`fake_confluence.py`, which insists on the bearer token) and an OpenAI-compatible
model endpoint (`llm_stub.py`). Everything else is the code that ships.

It is not part of `pytest` or `vitest`: it needs Docker and a browser.

```bash
# once
#   the environment, with uv 
uv sync
#   the console's built web app
(cd frontend && npm ci && npm run build)

# the browser and the database: the run finds a Chromium -- a system one, or one
# Playwright downloaded -- and starts and removes its own Postgres.
uv run python e2e/run.py                  # everything
uv run python e2e/run.py scenario_mcp     # one part of it, by function name
```

Nothing else is needed if a Chromium is on `PATH` (the `chromium` package on
Arch, Debian and friends). Otherwise install one to Playwright's own directory
and the run finds it there:

```bash
(cd e2e && npm install && npx playwright install chromium)
```

| Variable | Default | |
|---|---|---|
| `E2E_PG_ADMIN_DSN` | none | Point the run at a Postgres you already have: a superuser DSN it may drop and recreate `kb_e2e` in. Without it the runner starts a throwaway container (below) and removes it afterwards. |
| `E2E_PG_PORT` | `55432` | The loopback port the throwaway Postgres is published on. Change it if something else holds that port. |
| `E2E_PG_IMAGE`, `E2E_PG_CONTAINER` | the `kb-db` image, `kb-e2e-db-<pid>` | The container it starts: image and name. |
| `E2E_WORK` | a new temp directory | Logs, the working `kb-sources.yaml`, screenshots and every API response the browser saw. |
| `E2E_CHROMIUM` | found automatically | The browser executable. Left unset, the run looks for one: `chromium` (or `chromium-browser`, `google-chrome`, `chrome`) on `PATH` — a browser the system packager installed — then any Chromium under `PLAYWRIGHT_BROWSERS_PATH`, `~/.cache/ms-playwright` or `/opt/pw-browsers`. Set it for a browser somewhere else. |
| `E2E_PLAYWRIGHT_FROM` | this directory | Where `node_modules/playwright` is found. |
| `E2E_ADMIN_PORT`, `E2E_MCP_PORT`, `E2E_MCP_PUBLIC_PORT`, `E2E_WIKI_PORT`, `E2E_LLM_PORT` | `8324`, `18322`, `18323`, `18090`, `18080` | The ports it binds. **Every one must be free before it starts**: the runner waits for the processes it started itself, and it refuses to run when a port belongs to something else rather than wait on a stranger's server. Set one to run beside a live stack — the operator's own console holds 8324. |

Ports used: 8324 (console), 18322 (MCP, internal listener), 18323 (MCP, public listener), 18090 (fake wiki), 18080 (fake model).

## The database it uses

Without `E2E_PG_ADMIN_DSN`, the run starts its own Postgres — the same image the
`kb-db` service uses, on `127.0.0.1:55432` — and removes it on the way out,
including when a scenario fails. Nothing is left behind and your live catalog's
database is never touched. It waits for a real connection before going on, not
for `pg_isready`, which answers while the server still refuses connections.

To use a database of your own instead, set `E2E_PG_ADMIN_DSN` to a superuser DSN
that may drop and recreate a database. The run then removes nothing.

## What it covers

1. Sign-in and what is refused without it
2. Adding a source from the console: the file, its comments and `${VAR}` placeholders, the revision history, the DB mirror
3. Enabling it and keeping its text; the first sync starting by itself; dry run changes nothing; a full sync updates only what changed. Then the graph: a vocabulary through the console's editor, edges extracted at sync with provenance, served through `kb_entity` / `kb_related` and the console's read-only Graph view
4. What an agent sees, through `kb-mcp`: search, and `kb_get` paging a long document — and that the
   published listener refuses a request with no token, and one carrying only the trust headers
5. The wiki changes: an incremental pass picks up edits but never concludes a page is gone; a full pass does
6. Failures: a broken wiki is a recorded error, Issues shows it, the next request works; a scheduler without its credential is named in Issues, never its value
7. Manual records: written from an unanswered search, summary drafted, published, found in Persian, read with `kb_get`, summary-only edit, delete
8. The syncing switch refuses a requested sync but still publishes a manual record
9. A hand edit between preview and apply is a 409 and is recorded
10. Deleting a source retires its entries and their kept text
11. The scheduler is killed mid-run: the run and its request are closed, and a restart does not make every cadence due
12. The graph view at the reported eight neighbours: a hub with long-titled neighbours draws every label clear of the others, measured in the browser's real font boxes
13. An operator cancels a sync that is already running: the run stops and is recorded cancelled, not failed
14. No credential in any API response or log, and none in the console's environment
15. Guessing the token is locked out; a script holding it is not

Pass scenario names (a substring is enough) to run some of them, e.g.
`python e2e/run.py add_source`; later scenarios depend on earlier ones, so
that is for debugging, not for CI.
