# Knowledge Manager: knowledge catalog

The catalog of **what knowledge exists in your organization and exactly where it
lives**, served to AI clients over MCP. It holds pointers and multilingual
summaries, never document bodies: a client finds the right document here, then
reads it live from its source with the asking user's own credentials.

This is the operator's guide. The design and its requirements are the specs
under [`../specs/`](../specs/); the code's own internals are
[`../README.md`](../README.md).

## What runs

| Service | What it does | Exposed |
|---|---|---|
| `kb-db` | The catalog's own Postgres | no port |
| `kb-init` | `kb init`: roles, schema, grants, `config/sources.yaml`. Runs once per `up` and exits | not running |
| `kb-mcp` | `kb_search` / `kb_get` over MCP. Read-only role, no credentials | `127.0.0.1:8322` |
| `kb-scheduler` | Syncs on the configured cadences, drains the refresh and request queues | no port |
| `kb-cli` | One command and exits. Connects as the database owner. Opt-in (`--profile cli`) | not running |
| `kb-webhook` | GitLab push events. Opt-in (`--profile webhook`) | loopback only |
| `kb-admin` | The admin console, its own image. Opt-in (`--profile admin`) | loopback only |

```bash
cp .env.example .env     # set POSTGRES_PASSWORD and READER_PASSWORD (openssl rand -hex 24)
docker compose up -d --build
docker compose run --rm kb-cli check     # what is ready, and what is not
```

Operator commands below are written `kb <command>`; against a running
deployment that is `docker compose run --rm kb-cli <command>`.

## Reaching the catalog

The MCP endpoint is `http://127.0.0.1:8322/mcp` (streamable HTTP). Out of the
box **it has no authentication**: it is published on loopback only, and every
caller is anonymous -- it sees the sources with no `groups:` or `roles:` and
nothing else. Two ways to put something in front of it: require logins through an
OIDC provider (next section), or put an authenticating proxy on the port. Either
way, before you widen `MCP_BIND` decide what is left unrestricted -- `groups:`
and `roles:` in `config/sources.yaml` are the switches, and a source with kept
text (`store_raw_content`) hands over that text too.

## Requiring logins (optional)

To make agents act as named people, point the server at an OIDC provider --
anything that publishes an OpenID Connect discovery document. A step-by-step
Keycloak setup, mappers included, is in [`SSO.md`](SSO.md). Set two values in
`.env` and restart `kb-mcp`:

```bash
OIDC_ISSUER=https://sso.example.com/realms/example
OIDC_AUDIENCE=kb
```

Every MCP request then needs a valid bearer token, and the token's claims
decide who the caller is:

- **The `groups` claim** says which sources the caller sees. The names must be
  the same names `config/sources.yaml` uses (step 6 below). Providers usually
  let you choose whether the claim carries plain group names or full group
  paths -- pick one convention, and check a real token against a restricted
  source before trusting it.
- **The `roles` claim** rides on the caller; the role `admin` makes it an
  operator: it sees every source, restricted or not. Map your provider's admin
  role into that claim. **An admin token is as powerful as the shared console
  token it replaces** -- guard it like one.

Three things on the provider side, each of which fails loudly but confusingly
when missed:

1. **A client for the catalog**, whose resource identifier is the audience you
   set above.
2. **An audience mapper**, so tokens carry `aud`. Many providers emit no `aud`
   by default; without one, every token is refused.
3. **A `roles` claim.** A token carrying no role information raises nothing --
   it simply has no roles, and no `admin`.

`OIDC_ISSUER` must match the token's `iss` exactly, trailing slash included.
Access tokens are short-lived by default: clients that send a fixed
`Authorization: Bearer` header (most agent CLIs today) need a fresh token when
one expires -- use the provider's device flow or account console, or a client
configured with a longer lifetime. Clients that speak OAuth themselves need one
more value, `OIDC_PUBLIC_URL` (this server's public base URL): the server then
advertises where to log in (RFC 9728), the client runs the flow itself -- a
public client with PKCE, no secret to store -- and refreshes on its own.

**Verify before you rely on it:** fetch a token as a user who should see a
restricted source, call `kb_search` with it, and confirm the source appears;
then fetch one as a user holding `admin` and confirm every source appears.

## Getting it filling

### 1. Credentials

Sync needs a **read-only service account**: it has to see a space in order to
catalog it. This is *not* the per-user credential a client reads a page with —
that check still happens at the source, as the user.

```bash
# .env -- every variable: CONFIGURATION.md
CONFLUENCE_BASE_URL=https://wiki.internal
CONFLUENCE_USERNAME=kb-bot
CONFLUENCE_PASSWORD=...                     # or CONFLUENCE_PAT
JIRA_BASE_URL=https://jira.internal
JIRA_PAT=...
GITLAB_BASE_URL=https://gitlab.internal
GITLAB_TOKEN=...                               # read_api scope is enough

OPENAI_BASE_URL=https://your-endpoint/v1     # the BASE url, ending in /v1
OPENAI_MODEL=<the model it serves>      # see its GET /v1/models
OPENAI_API_KEY=...                       # optional -- omit it if there is no key
SUMMARY_LANGUAGES=en,fa                     # what makes cross-language search work
TIMEZONE=UTC                                 # `at: "03:00"` means 03:00 here
```

Without the summarizer everything still runs — documents are catalogued under
their real titles, just undescribed, and cross-language search will not work.

Then confirm it is actually usable, rather than merely configured:

```bash
kb check
```

It reports each dependency separately — the database, the summarizer, the
source configuration — and names the one that is not ready. The summarizer
check asks the endpoint `GET <url>/models`, which is the call every
OpenAI-compatible server answers: it proves the protocol, and reports whether
the model you named is among the ones served. (A server can advertise
an id different from what it serves, so that part is reported, not enforced.)

The URL is the **base**, ending in `/v1`. A pasted `/v1/chat/completions` is
accepted and trimmed; something that is not a URL fails at startup.

### 2. Choose sources

```bash
kb discover            # what Confluence, Jira and GitLab actually contain
kb discover --write    # append them to config/sources.yaml, disabled
```

Discovery reports sizes (`412 pages -- Engineering`, `docs/ADRs: 14 files`) so
the decision is "yes, catalog this one" rather than "what exists?". Then edit
`config/sources.yaml`: delete what does not belong, set `enabled: true` on
what does. Re-running discovery later **never rewrites a line you edited** — it
only appends sources it has not seen, which makes it also the answer to "what is
new that the catalog isn't watching?".

Useful knobs, all optional:

```yaml
  - id: confluence-eng
    kind: confluence
    enabled: true
    spaces: [ENG, PRODUCT]
    # A page's labels decide its entry type -- curation happens in Confluence,
    # in the tool the authors already use.
    type_from_labels: { kb-glossary: term, kb-product: product, kb-team: team }
    exclude_labels: [archive, draft]
```

Labels also become the entry's tags, so a client can tell a draft from an approved
version when you map both to the same type.

### 3. First sync

```bash
kb sync --source confluence-eng --dry-run   # what it would read; writes nothing
kb sync --source confluence-eng             # for real
kb status
```

Then leave it alone: `kb-scheduler` takes over, and `docker compose logs -f
kb-scheduler` shows it working.

### 4. Connect a client

Point any MCP client that speaks streamable HTTP at `http://127.0.0.1:8322/mcp`.
It gets four read-only tools. `kb_search` takes the question twice -- as the user
wrote it (`queries`) and rewritten in the catalog's language
(`catalog_queries`, required) -- and returns lean hits with a `fetch` field
naming the tool and arguments that read the real document; a hit carries no
summary unless the client asks for one (`include_summary`), and hits that
relate in the graph carry a few bounded edges (`relations`) as a preview.
`kb_get` returns everything the
catalog knows about one entry and, for a source that keeps text, the document
itself page by page. `kb_entity` answers "what is X?" -- one named thing's
aliases and the entries describing it, grouped by source -- from stored data
alone, so it can be the first call. Its facets list a bounded sample with
the true match counts, so a common name stays an orientation call, not a
catalogue dump. `kb_related` returns one entry's typed
relations as bounded context, each with the provenance excerpt it was read
from, paged so no single answer grows past its limit. A client should search
or ask the entity door first, read the document the hit points at, say so
when nothing matched, and name what it used.

### 5. Optionally, share a source's full text

By default a client reads the real document live, as the user, with the user's
own credentials -- the catalog only says where it is. A source the client has no
tool for (a GitLab repository, say) stops at its summary: the client can say
*which* ADR answers a question, but not quote what it decided.

For a source where that is not good enough, keep its documents' text in the
catalog:

```yaml
  - id: gitlab-platform
    kind: gitlab
    store_raw_content: true          # per source; refused under defaults
    raw_content_max_bytes: 2097152   # optional; defaults.raw_content_max_bytes otherwise (10 MB)
```

**What this shares.** Every user who can reach the knowledge base can then read
that source's documents in full through `kb_get`, **whatever their access in
GitLab** (or Confluence, or Jira). There is no per-user check -- it is the same
all-or-nothing decision the catalog already makes about summaries, made for the
full text. Turn it on only for sources everyone may read.

**What happens.**

- The next sync of the source stores each document's text at the version the
  summary describes, with no extra model calls (`content_stored` in the
  report). Already-catalogued documents fill in on the next full pass
  (`kb sync --source <id>`), or as each one is next seen.
- Search results show `fetch: kb_get` for those documents, so the agents
  already follow it; `kb_get` returns the text in pages of 24,000 characters.
  Sources with a live tool (Confluence, Jira) keep it as their `fetch`.
- Text is never searched: results and their order do not change.
- A document over the cap keeps its first part, marked `truncated` with its
  original size; the client is told to say so and give the link for the rest.

**Revoking it.** Set `store_raw_content: false` (or delete the line) and sync
the source once, in any mode -- the scheduler's next incremental tick will do.
The report shows `content_purged`; nothing of the source's text remains. A
document deleted at the source loses its text on the next full pass, with the
entry.

**Cost.** Text documents are small: about 2-20 KB per ADR, so a thousand come to
roughly 20 MB before Postgres compresses them. `kb status` shows the
documents kept, how many were truncated, their text size and the table's size
on disk under `raw_content`.

### 6. Optionally, restrict a source to groups or roles

A source with `groups:` is visible only to callers who are in one of them:

```yaml
sources:
  - id: eng-runbooks
    kind: confluence
    spaces: [ENG]
    groups: [engineering]      # no groups, or [], = everyone
```

A source with `roles:` is gated by role, ahead of its groups: only callers holding
one of those roles see it, and its `groups` are then ignored for access:

```yaml
sources:
  - id: finance-reports
    kind: confluence
    spaces: [FIN]
    roles: [finance-reader]    # names a role = only role holders see it
```

Who holds a role or is "in a group" is decided at the front door: with
`OIDC_ISSUER` and `OIDC_AUDIENCE` set, from the token's `roles` and `groups`
claims (above); without them, every caller is anonymous. So out of the box only
sources with neither `groups:` nor `roles:` are reachable over MCP. The rules to
know:

- A caller with no group or role information -- anonymous callers today -- sees
  only sources with neither `groups:` nor `roles:`.
  Restricted entries do not appear in search, counts or limits, and reading one
  by id answers "not found", exactly like an id that does not exist.
- A role gate is not bypassed by a group: a caller in the source's groups but
  holding none of its roles still cannot see it.
- Kept text (`store_raw_content`) follows its source: it is as visible as the
  entry.
- The scheduler writes a source's visibility to the catalog database within a
  tick of the file changing, and before it writes any entry of that source.
  Removing a source from the file does not widen access: its visibility stays in
  force while it still has entries, until the entries are retired.
- A source with no recorded visibility at all is hidden from everyone (fail
  closed). A new source is recorded as unrestricted until you add `groups:` or
  `roles:`.
- The CLI, scheduler and admin console are operator tools and see everything.
  The console does not edit visibility: change the `groups:` / `roles:` line in
  `sources.yaml`.

### 7. Optionally, extract relations (the graph)

On top of the catalog, the system derives a graph: positioned excerpts of
synced documents plus typed relations between entries ("the gateway depends
on the refunds service"). It is derived data -- everything in it comes from
the source documents, and a correction is made there, not in the graph.

Relation extraction is per source and off by default. Give a source a
vocabulary in `sources.yaml` and its documents get extracted at sync time:

```yaml
sources:
  - id: eng-runbooks
    kind: confluence
    spaces: [ENG]
    graph:
      kinds: [depends_on, owned_by, part_of]   # the only relations allowed
      entity_types: [project, system, team]
```

What to know:

- Only triples inside the vocabulary are stored; anything else is rejected
  and counted in the run. Edges point at catalog entries, never at strings:
  a name that resolves to no entry is rejected too.
- Every edge carries provenance -- the entry whose text made the claim, and
  the excerpt position it was read from. `kb_related` and the console show
  it, so a claim can always be traced back to its document.
- Results are cached per document version: re-syncing an unchanged document
  costs no model call, and changing a vocabulary re-extracts on the next
  sync (the cache key includes the vocabulary).
- Visibility inherits: a relation is served only when both of its entries
  are visible to the caller, exactly like the entries themselves.
- After a vocabulary or chunking change, run `kb graph rebuild` (the
  operator CLI): it recomputes the edge layer from the cache in one
  transaction. Excerpts are the documents' own text and are refreshed by
  syncing the source, not by the rebuild.
- The admin console's Graph view is read-only: top nodes, one node's
  record, its relations and its excerpts. It never writes the graph.

### 8. Optionally, index code structure (the code layer)

A GitLab source can additionally index its repositories' structure: their
endpoints, events, topics, jobs and the edges between them, as a second
derived layer under the document graph. It answers "what breaks if I change
this?" and "what happens when this fires?" over the code, every hop carrying
the relation and the evidence that connect it. It is off by default.

Turn it on per source in `sources.yaml`:

```yaml
sources:
  - id: payments-api
    kind: gitlab
    base_url: https://git.example.com
    token_env: GITLAB_TOKEN
    projects: [org/payments-api]
    extract_code: true
```

What to know:

- Indexing runs at sync time, for each repository whose commit changed: the
  source's own archive is fetched once per repository (the same read-only
  token the source already uses) and parsed locally by the extraction tool.
  No model call, no clone, and nothing is ever written to the repository.
- Each indexed repository gets exactly one catalog entry of type `system`,
  located at the repository's URL -- created through the same single write
  funnel as every other entry. Impact and trace answers group their hops
  under it, with the entry's owning team when it has one.
- Claims about the code arrive in two grades. What the parser states
  explicitly is live at once. What it infers waits in the console's **Review**
  queue until a human accepts, rejects or corrects it; a decision is stored
  beside the claim, survives regeneration, and is cleared when the evidence
  it judged moves. Until then an inferred claim reaches no answer.
- Facts are derived data: fix them at the source. Re-syncing a repository
  re-extracts it, and your decisions survive the re-extraction.
- `kb code rebuild` recomputes the code graph from the stored maps in one
  transaction -- the ops path after a migration or an extraction change.
  Facts and decisions survive it: they are the human lens over the layer and
  cannot be recomputed. Sync a source to re-extract the maps.
- Visibility inherits from the source: code nodes are served only to callers
  who can see the source's entries, and a trace crossing a visibility
  boundary stops there -- the invisible remainder never appears.

## How it stays current

Four mechanisms, each switchable per source in `config/sources.yaml`:

| Mechanism | Default | What it is for |
|---|---|---|
| `incremental` | on, `every: 15m` | The backbone: asks each source only what changed since its checkpoint |
| `lazy_refresh` | on, `stale_after: 24h` | `kb_get` on a stale entry queues it; the scheduler re-reads that one document |
| `full_scrape` | on, `at: "03:00"` | The only pass that detects deletions, moves and missed events |
| `webhook` | off | GitLab push events, for seconds instead of minutes |

Two properties hold everywhere, and are worth knowing before tuning anything:

- **An unchanged document costs nothing.** Content is hashed, so a re-run makes
  no model call and no write. A 15-minute cadence over a quiet wiki is close to
  free.
- **Only a full pass may conclude something is gone.** An incremental run only
  ever sees what changed, so treating its silence as deletion would empty the
  catalog. Deletions are soft — the row stays, with its date.

### The GitLab webhook (optional)

```bash
# .env
WEBHOOK_SECRET=<long random string>
```

```bash
docker compose --profile webhook up -d kb-webhook
# GitLab: Settings > Webhooks > URL http://<host>:8323/gitlab, Secret token = the same
```

It validates the secret, queues the changed paths, and returns. The scheduler —
which holds the credentials and the writable role — does the refreshing. So the
worst a forged request can achieve is a re-read of documents you already have.

## Day to day

```bash
kb status                     # counts by source and type, overrides, gaps, schema
kb sources                    # what is configured, and which switch each mechanism is on
kb sync --source <id> [--mode incremental] [--dry-run]
kb graph rebuild              # recompute the edge layer after a vocabulary change
kb code rebuild               # recompute the code graph after a migration or extraction change
kb gaps                       # searches that found nothing
kb override set --id <entry> --summary 'en=Better text' --note 'why'
kb override clear --id <entry>
docker compose logs -f kb-scheduler
```

**Gaps are the most useful thing here.** Every search that matched nothing is
recorded, so `gaps` is a ranked list of what your organization has not written
down — generated from real questions rather than guesses.

**Overrides** are corrections that survive every later sync. The entry keeps
being regenerated from its source; your text is re-applied on top. `exclude`
retires an entry from search without touching anything upstream.

### Switching syncing off

```bash
# in config/sources.yaml
approved: false
# or, without editing anything -- and this wins over the file
SOURCES_APPROVED=false
```

Per-source `enabled:` is the everyday control; `approved` is the one switch for
an incident. Every command reports which of the two it used.

## The admin console

A web page for what the commands above do, plus the things that are awkward at a
prompt. It is its own image and is off until you ask for it. Set `ADMIN_TOKEN`
and `ADMIN_DB_PASSWORD` in `.env` (so `kb init` creates the `kb_admin` role),
then:

```bash
docker compose up -d                                   # runs kb init, creating the role
docker compose --profile admin up -d --build kb-admin  # http://127.0.0.1:8324 -- sign in with ADMIN_TOKEN
```

It listens on `127.0.0.1` only. To reach it from elsewhere use an SSH tunnel, or
put a TLS-terminating proxy you control in front of it and set
`ADMIN_COOKIE_SECURE=true`; the token is the only credential, so do not
expose it plain. Rotating the token is changing it in `.env` and restarting `kb-admin`
(every session ends).

**Signing in through your provider instead (optional).** The console can trade
the shared token for a provider login. Set three values in `.env` -- they turn
it on together or not at all, and a half-set configuration refuses to start:

```bash
OIDC_ISSUER=https://sso.example.com/realms/example   # the same provider as above
ADMIN_OIDC_CLIENT_ID=kb-console
ADMIN_SESSION_SECRET=$(openssl rand -hex 24)
ADMIN_PUBLIC_URL=https://kb.example.com
```

On the provider side:

1. **A client for the console**, whose redirect URI is exactly
   `ADMIN_PUBLIC_URL` + `/auth/callback`. The flow uses PKCE, so a public
   client works; `ADMIN_OIDC_CLIENT_SECRET` is only for a confidential client.
2. **A `roles` claim carrying `admin`** for the people who should get in -- the
   same claim and role the MCP front uses above. Everyone else signs in
   successfully and is then refused with a "not an admin" page.

When it is live the shared token stops working -- pasting it or presenting it
as a bearer opens nothing -- and the login page offers a single "Sign in with
SSO" link. Sessions are signed with `ADMIN_SESSION_SECRET`: rotate it (and
restart `kb-admin`) to sign everyone out, exactly as with the token. Behind
anything but loopback also set `ADMIN_COOKIE_SECURE=true`. To go back to the
token, remove the three variables and restart.

| Screen | What it is for |
|---|---|
| Overview | Is the scheduler alive, is syncing on (and whether the file or `SOURCES_APPROVED` says so), the last day's runs, what is queued, and a dependency check |
| Sources | Every source with its policy, counts and last run. Add, edit, enable, disable, delete, change a cadence, purge kept text, switch syncing off |
| Form records | Knowledge you write by hand (below) |
| Schedules | Each source's mechanisms: cadence, last run, next due. Cadences are edited on the source |
| Reports | Every run — scheduled, requested, webhook or CLI — with counts, the documents it rejected, and the error |
| Review | The inferred claims about code, waiting for a human: accept, reject or correct each one, with instructions for the re-extraction. Explicit claims never appear here — they are live without review |
| Issues | Failed runs, sources the scheduler cannot authenticate, refreshes that keep failing, and **searches that found nothing**, each with a shortcut to write the missing record |

**What it can and cannot do.** The console never writes the catalog; its
database role cannot. Triggering a sync, purging kept text, retiring a source's
entries, publishing a record and deciding a review item are *requests* that
`kb-scheduler` executes on its next tick (about ten seconds), one at a time, so a request waits behind a
sync that is already running. The screens say "queued", then "running", then
show the run.

**Editing sources.** Every change is two steps. The console shows the exact
diff to `config/sources.yaml` and a warning for anything that matters — most
of all that a source with `store_raw_content` makes its full text readable by
every catalog user — and writes only after you tick that you have read it. It
keeps your comments and your `${VAR}` placeholders, never writes a secret
(credentials stay `*_env` names), refuses to overwrite a file that changed since
the preview, and records each change, with the file before and after, so it can
be undone by hand (History). A change made to the file outside the console is
noticed and recorded too; **the file always wins**. The file is edited in place,
which is why `kb-admin` runs as root by default (`CONTAINER_USER` changes that);
if it cannot write the file, the console says so and stays read-only.

**What the console will not write.** The scheduler resolves `${VAR}`
placeholders and credential variable names from its whole environment -- every
secret in `.env` -- and sends a source's
credential to the URL the file names. So from the console a placeholder may only
name a variable ending in `_URL`, `_URI`, `_HOST`, `_ENDPOINT` or `_DOMAIN`, and
a `token_env` must end in `_TOKEN` or `_PAT` and not belong to another
component (`ADMIN_*`, `POSTGRES_*`, `JWT_*`, `CREDS_*`, …). The approval also states which
credential goes to which server. Anything else is a hand edit of the file on the
host, which is a deliberate act there. Source ids are not case-sensitive (`Docs`
and `docs` would write the same entries), and `form` is reserved in any case.

Known limits of the editor: when a change replaces a source's whole
`mechanisms:` block, comments inside that block are not kept; a file indented in
a style the editor cannot reproduce (for example `- id:` flush with `sources:`)
is refused with a parse error rather than rewritten, so edit that one by hand.

**Entries of a source you deleted** stay searchable, because only a sync can
retire an entry and nothing syncs a deleted source. The console offers to remove
them when you delete the source, and lists any it finds afterwards. Removal
hides them (and drops their kept text); it is reversible.

### Form records

For knowledge that is written nowhere else. A record has a title and a summary
per configured language (Persian is laid out right to left), a text in
Markdown, a type, tags, keywords, other names and an owner. Saving it queues a
sync of the built-in `form` source, and it then behaves like any other entry:
searchable in every language, readable with `kb_get`, soft-deleted when you
delete the record.

- **Everyone who uses the catalog can read it**, whatever their access
  elsewhere. A record's text is always kept (that is how agents read it), so
  the editor says so before you write; do not put a secret or a restricted
  document in one.
- **Generate summary** asks the summarizer model to describe the text and fills
  the fields. It is a draft: nothing is saved until you save, you can undo it,
  and it only fills the languages and keyword lists, never replacing a title you
  wrote. What you save is used as written — the model is not asked again when
  the record is synced, and editing only the summary still republishes the
  entry. With no summarizer configured, write the summary by hand; the record
  is still findable by its title and keywords.
- **Read as an agent** shows the record the way `kb_get` returns it, a page at
  a time with the same offsets and totals, once it is published.
- Records are in the `form_record` table, so they are in a volume backup — and,
  unlike entries, they are **not** rebuildable from any source.

## Backup and restore

Back up the `kb_data` volume, and keep `.env` with it: a restored database only
accepts the passwords it was made with. What is actually irreplaceable in it is
small: the **overrides**, the **gap log**, the **sync checkpoints**, and — if you
use the console — the **form records** and the **source configuration history**.
Entries, the search index and kept document text are derived — losing them costs
one `kb sync` per source, not a restore.

The schema is one migration, applied by `kb init` (which `docker compose up` runs
before anything else starts). It records what it applied and skips the rest, so
an upgrade is always "run `docker compose up -d --build` and the new migrations
apply".

## When something looks wrong

| Symptom | Where to look |
|---|---|
| `kb_search` returns nothing | `kb status` — is anything catalogued? Then `kb sources` — is a source enabled, and is `approved` true? |
| The catalog is not updating | `docker compose logs kb-scheduler`. A failing source is recorded and retried at its next cadence, not every tick |
| `{"error": {"type": "not_approved"}}` | Syncing is switched off; the message says whether it was the file or `SOURCES_APPROVED` |
| `{"error": {"type": "missing_credential"}}` | The named variables are unset — sync needs a service account, not a user's credential |
| `kb check` says the summarizer is not ok | The error is in the report, and a 401 with no key sent adds the hint to set `OPENAI_API_KEY` (optional otherwise). "Not an OpenAI /models list" means the URL points at something else — a proxy, a login page |
| A scheduled run fails with "summarizer is not usable" | The scheduler runs the same check as `kb check` before any run that summarizes, and refuses rather than catalogue documents undescribed. Fix the endpoint or `OPENAI_MODEL`/`OPENAI_API_KEY` (the error carries the endpoint's own message, e.g. a 403); the next cadence tries again with no action needed |
| Entries exist but have no summaries | `OPENAI_BASE_URL`/`OPENAI_MODEL` are unset, or the endpoint was down when they were catalogued. Re-syncing after fixing it fills them in |
| The nightly pass runs at the wrong hour | `TIMEZONE`. `at: "03:00"` is read in that zone; the default is UTC |
| The console says the scheduler has not reported, or a request stays queued | `docker compose logs kb-scheduler`. Requests are served by the scheduler; a stopped one means nothing runs. A sync already running delays them |
| The console cannot sign you in | `ADMIN_TOKEN` must be at least 32 characters and is compared exactly; repeated failures lock the address out for a few minutes |
| The console is read-only for sources | The file is mounted read-only or owned by someone `kb-admin` does not run as — see `CONTAINER_USER` in `.env.example` |
| A saved record never becomes "published" | The scheduler has to run the `form` source: check its logs. Records publish even with syncing switched off or an unreadable sources file |
| `kb_get` returns `content: null` for a source with `store_raw_content: true` | The source has not been fully synced since the flag was turned on (`kb sync --source <id>`), or the document changed since the last sync — text is only served at the version its summary describes. `kb sources` shows the effective setting under `raw_content` |

## Design constraints

- **The catalog stores no document text unless a source opts in.** Answers
  come from the live document, read as the user, so source permissions keep
  working and nothing goes stale behind your back. A source marked
  `store_raw_content` trades that for reach (step 5 above): its text is kept,
  versioned with its summary, and readable by everyone.
- **Reading and writing are different privileges.** `kb-mcp` has a read-only
  database role and no source credentials at all; `kb-scheduler` and `kb-cli`
  have both. That is why a stale entry read by a client is *queued* for refresh
  rather than refreshed on the spot.
- **Nothing a model can call may write.** Both MCP tools are read-only.
