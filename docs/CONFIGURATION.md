# Knowledge Manager: knowledge catalog configuration

Everything that configures the catalog, and where it lives. The service reads
exactly two things: its env file, `.env`, and its source configuration,
`config/sources.yaml`.

| File | Template | Holds |
|---|---|---|
| `.env` (gitignored, `chmod 600`) | `.env.example` | Database passwords, source credentials, the summarizer endpoint, timezone, languages, webhook secret |
| `config/sources.yaml` (gitignored) | `src/kb/resources/sources.yaml.example` | *Which* spaces, projects and repositories are catalogued, and on what cadence. Credentials are only ever *named* here (`token_env:`), never written |

You create `.env` yourself (`cp .env.example .env`, then fill in the passwords
with `openssl rand -hex 24`). `kb init` -- run for you by `docker compose up` --
writes `config/sources.yaml` from the template when it is missing, and never
touches one that exists.

## Which service sees what

The services are in [`compose.yaml`](../compose.yaml).

| Service | Gets | Why |
|---|---|---|
| `kb-init` (one-shot) | The owner DSN, `READER_PASSWORD`, `ADMIN_DB_PASSWORD` -- an explicit list | It creates the roles and the schema, so it needs the owner and the passwords it hands out |
| `kb-mcp` (query path) | `DATABASE_URL` (as `kb_reader`), `MCP_HOST`, `MCP_PORT`, `SUMMARY_LANGUAGES`, the `OIDC_*` values -- nothing else, no env file | It must not be able to see the owner credential or any source credential (NFR-CFG-03) |
| `kb-scheduler`, `kb-cli`, `kb-webhook` | All of `.env`, plus the owner DSN | They sync, so they hold the source credentials and the writable role |
| `kb-admin` (opt-in) | The `ADMIN_*` values, the summarizer endpoint and `TIMEZONE`/`SUMMARY_LANGUAGES`, and a DSN as `kb_admin` -- an explicit list, no env file | A web-facing process must never see a source credential (FR-ADM-15) |
| `kb-db` | The three `POSTGRES_*` values, as Postgres's own `POSTGRES_*` | |

## Variables

All live in `.env` unless a row says otherwise.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `POSTGRES_DB` | no | `kb` | Database inside the `kb-db` service. |
| `POSTGRES_USER` | no | `kb` | Owner role. Sync and `kb init` connect as this. |
| `POSTGRES_PASSWORD` | yes | none | **Only takes effect when the database volume is first created.** Changing it later does not change the stored password; it just stops sync connecting. Every `docker compose` command fails until this is set. |
| `READER_PASSWORD` | yes | none | Password for `kb_reader`, the least-privilege role the query path uses: read the catalog, append to the gap log and the refresh queue, nothing else. `kb init` (re)applies it, so it can be rotated by editing `.env` and running `docker compose up -d`. |
| `CONTAINER_USER` | no | `0:0` | uid:gid the one-shot services (`kb-init`, `kb-cli`) and the console run as. Set it to your own (`$(id -u):$(id -g)`) so `config/sources.yaml` is owned by you. |
| `CONFLUENCE_*` / `JIRA_*` | for sync | none | A **read-only service account**: sync must see a space to catalog it. Not the per-user credential a client reads a page with. A base URL plus a PAT, or a username/password pair. |
| `GITLAB_BASE_URL`, `GITLAB_TOKEN` | for GitLab sources | none | A read-only token (`read_api` is enough). The names are what `token_env:` in `sources.yaml` points at. |
| `OPENAI_BASE_URL` | no | none | An OpenAI-compatible **base** URL, ending in `/v1`. A pasted `/v1/chat/completions` is trimmed; a non-URL fails at startup. Unset means sync catalogs documents under their real titles, undescribed. |
| `OPENAI_MODEL` | no | none | The id the endpoint serves. `kb check` reports whether it is among them. |
| `OPENAI_API_KEY` | no | none | Optional: sent as `Authorization: Bearer …` when set, omitted when empty -- many self-hosted endpoints need no key. |
| `SUMMARIZER_TIMEOUT_SECONDS` | no | 600 | How long one model request may take, in seconds. Summaries are not streamed -- the reply arrives complete -- so a slow model needs minutes; too low and summaries time out and entries stay undescribed. The compatibility probe keeps its own short timeout, so `kb check` fails fast against a stuck endpoint either way. |
| `SUMMARY_LANGUAGES` | no | `en` | Comma-separated, e.g. `en,fa`. Every entry is catalogued in each, which is what lets a question in one language find a document written in another. The MCP server names these in `kb_search`'s description. |
| `TIMEZONE` | no | `UTC` | IANA name (e.g. `UTC`). The nightly full scrape's `at: "03:00"` means 03:00 *here*; everything else compares instants and is unaffected. An unknown name fails at startup. |
| `SOURCES_APPROVED` | no | `true` | The kill switch: `false` stops every source syncing without editing `sources.yaml`. Overrides the file's own `approved:`, and every command reports which one it used. |
| `MCP_BIND` / `MCP_PORT` | no | `127.0.0.1` / `8322` | Where the MCP server is published on the host (read by `compose.yaml`). Without the `OIDC_*` values below there is **no authentication**, so keep it on loopback unless something in front of it authenticates. |
| `WEBHOOK_SECRET` | for the webhook | none | Without it the receiver refuses to start. Set the same value in GitLab's webhook settings. |
| `WEBHOOK_PORT` | no | `8323` | Host port, bound to `127.0.0.1` only. |

### Caller authentication (optional)

See [`OPERATOR_GUIDE.md`](OPERATOR_GUIDE.md) for the provider-side setup;
[`SSO.md`](SSO.md) walks a Keycloak configuration step by step. All three go to `kb-mcp` and nowhere else; none is a secret.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `OIDC_ISSUER` | to require logins | none | The provider's issuer URL, exactly as tokens carry it. With `OIDC_AUDIENCE` it turns authentication on: every MCP request needs a valid bearer token, and a caller's token groups drive which sources it sees (FR-AUTH). At startup the server reads the provider's discovery document; an issuer it cannot reach fails startup, naming this variable. |
| `OIDC_AUDIENCE` | to require logins | none | The expected `aud` claim -- the resource identifier registered in the provider. A token issued for any other audience is refused. |
| `OIDC_PUBLIC_URL` | no | none | This server's public base URL. With it the server advertises protected-resource metadata (RFC 9728) so OAuth-capable clients discover the provider and run the login flow themselves; without it, clients that send a fixed token still work. Meaningless without the two above. |

### Admin console (optional)

Off unless started with `docker compose --profile admin up -d --build kb-admin`.
See [`OPERATOR_GUIDE.md`](OPERATOR_GUIDE.md#the-admin-console). Set the first two
**before** `docker compose up`, so `kb init` creates the console's database role.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `ADMIN_TOKEN` | to run it, unless SSO is configured | none | The one credential for the console, at least 32 characters; it refuses to start without it or a full SSO configuration. Sessions are signed with a key derived from it, so changing it signs everyone out. Retired when console SSO is live. |
| `ADMIN_DB_PASSWORD` | to run it | none | Password for `kb_admin`, the database role the console uses: it reads everything and writes only its own tables, never the catalog. Use letters and digits (it is put into a connection URL). |
| `ADMIN_PORT` / `ADMIN_BIND` | no | `8324` / `127.0.0.1` | Where it is published. Widen the bind only behind a TLS proxy you control. |
| `ADMIN_COOKIE_SECURE` | no | `false` | Set `true` behind TLS so the session cookie is never sent in the clear. |
| `ADMIN_SESSION_HOURS` | no | `12` | How long a login lasts; at most 168 (one week). Not a security boundary on its own -- changing `ADMIN_TOKEN` ends every session at once. |
| `ADMIN_FORWARDED_ALLOW_IPS` | no | empty | The address of a reverse proxy in front of the console (comma separated; `*` trusts everyone, do not). Only from these is `X-Forwarded-For` believed. Without it, behind a proxy, every visitor is the proxy: five wrong guesses from anyone lock the login for everyone. Also have the proxy pass `Host` unchanged -- the console compares it with the browser's `Origin` -- and set `ADMIN_COOKIE_SECURE=true`. |

Console SSO (FR-AUTH-09), optional: sign in through the OIDC provider instead
of the shared token. `ADMIN_OIDC_CLIENT_ID`, `ADMIN_SESSION_SECRET` and
`ADMIN_PUBLIC_URL` turn it on together or not at all -- a half-configured
console refuses to start, naming what is missing. [`SSO.md`](SSO.md) walks a
Keycloak configuration step by step. `OIDC_ISSUER` (above) names
the provider; setting it alone does not change the console.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `ADMIN_OIDC_CLIENT_ID` | for SSO | none | The console's client, registered at the provider. Its redirect URI must be exactly `ADMIN_PUBLIC_URL` + `/auth/callback`. PKCE is on, so the client may be public. |
| `ADMIN_OIDC_CLIENT_SECRET` | no | none | Only a confidential client needs one; leave it empty for a public client. |
| `ADMIN_SESSION_SECRET` | for SSO | none | Signs the session cookie when SSO is live, at least 32 characters (`openssl rand -hex 24`). Changing it signs everyone out. |
| `ADMIN_PUBLIC_URL` | for SSO | none | This console's public URL, e.g. `https://kb.example.com`. The login state cookie needs `ADMIN_COOKIE_SECURE=true` behind anything but loopback. |

When SSO is live the shared token stops working -- neither pasted nor as a
bearer -- and only callers whose verified token carries the `admin` role claim
get in; everyone else is refused with a "not an admin" page. See
[`OPERATOR_GUIDE.md`](OPERATOR_GUIDE.md#the-admin-console) for the
provider-side setup.

The console reads `OPENAI_*` and `SUMMARY_LANGUAGES` too (for "generate
summary" and the languages of a record). It is given no source credentials.

Set by compose or the image, not by you:

| Variable | Notes |
|---|---|
| `DATABASE_URL` | Built per service: `kb-mcp` connects as `kb_reader`, the console as `kb_admin`, everything else as the owner. Set it yourself only to run the CLI against the catalog from elsewhere. |
| `MCP_HOST` | `0.0.0.0` in the container so the published port reaches it; default `127.0.0.1` outside. |
| `WEBHOOK_HOST` | `0.0.0.0` in the container; the host side is bound to loopback. |
| `SOURCES_FILE` | Set by every sync service and the console to `/opt/kb/config/sources.yaml`, where compose mounts `config/sources.yaml`. The code's own default (`/opt/config/sources.yaml`) is only used when running outside compose. Only sync and discovery load it; the MCP server never does, so a malformed source config cannot break search. |
| `ADMIN_STATIC_DIR` | The admin image sets it to `/opt/kb/web`, where its build step puts the console's web app. |

Two query-path settings are not configurable through `.env`:
`SEARCH_DEFAULT_LIMIT` (hits returned when a caller doesn't say, `8`) and
`STALE_AFTER_HOURS` (how long an entry may go unverified before results mark
it `stale`, `24`).

## Sources

Sources live in `config/sources.yaml`. `kb discover` drafts it from what
Confluence, Jira and GitLab actually contain, writing every candidate disabled. A
source syncs once you set `enabled: true` on it; `approved: false` (or
`SOURCES_APPROVED=false`) stops all of them at once. `${VAR}` and
`${VAR:-default}` work anywhere except in comments, resolved from the same
environment the sync services have -- that is, `.env`.

`groups: [name, ...]` on a source restricts who sees its entries (and its kept
text) to callers in one of those groups; no `groups:` or an empty list means
everyone. Names are 1-128 characters, no comma or control character, no
duplicates, and the key is refused under `defaults`. Every caller is
anonymous and sees only sources without `groups:` or `roles:`.

`roles: [name, ...]` follows the same naming rules and, when present, gates the
source ahead of its groups: only callers holding one of those roles see it, and
its `groups` are then ignored for access. An empty `roles` falls back to the
group rule. The role names are matched against the `roles` claim of a verified
token (§ Caller authentication).

A source may carry a `graph:` block -- the relation vocabulary for the derived
graph layer (specs/009-knowledge-graph):

```yaml
graph:
  kinds: [depends_on, owned_by, part_of]   # the only relations extractable
  entity_types: [project, system, team]
```

Kinds are single tokens of at most 64 characters, listed once; the block refuses
unknown keys like every other model here. A source without `graph:` (or with no
`kinds`) extracts no relations -- its documents still get their positioned
chunks. There is no environment variable: the vocabulary is part of *what* the
source is, so it lives with the sources. Changing the list changes the
extraction cache key, so the next sync re-extracts that source's documents;
`kb graph rebuild` recomputes the edge layer from the cache without waiting for
a sync.

A GitLab source may also set `extract_code: true` (default `false`), which
indexes the repositories' code structure -- endpoints, events, topics, jobs
and their edges -- at sync time (specs/010-cross-repo-facts). The sync fetches
each changed repository's archive with the source's own token and parses it
with the extraction tool, which ships pinned in the server image; if the tool
cannot run for one repository, the run records it and continues. There is no
new environment variable, and the flag changes nothing about what the
repository is -- it only says what `kb` derives from it. Inferred claims wait
in the console's review queue; see the operator guide.

## Backup

Losing the `kb_data` volume costs the gap log, the sync checkpoints, the console's
manual records and its source history; the catalog itself is rebuilt from its
sources (`kb sync`). Back up the volume, and keep `.env` with it: a restored
database only accepts the passwords it was made with.
