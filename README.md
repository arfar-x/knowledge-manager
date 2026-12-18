<div align="center">

# 📚 Knowledge Manager (`kb`)

**A knowledge platform for your organization: a searchable catalog of what knowledge exists, and a derived graph of how it relates.**

Served over [MCP](https://modelcontextprotocol.io) · Self-refreshing · Pointers, never document bodies

[🚀 Run it](#-run-it) · [🧰 What it exposes](#-what-it-exposes) · [🛠️ Develop](#️-develop) · [🗂️ Layout](#️-layout) · [🐳 Images](#-images)

</div>

---

## ✨ What it is

`kb` is a **knowledge platform**: a self-refreshing catalog and a derived graph
layer, built on one catalog of **pointers and multilingual summaries** — never
document bodies. A client searches the catalog and the graph, then reads the
real document live from its source, **with the asking user's own credentials**.

- 🔎 **Find** which document answers a question, in any language the catalog holds.
- 🔗 **Locate** it: every hit names the exact call that fetches the real thing.
- 🕸️ **See what relates** to what: a derived graph layer — positioned excerpts
  and typed relations with provenance — extracted at sync time, never written by hand.
- 🧬 **See what code connects**: a second derived layer over repositories —
  endpoints, events, topics, jobs and the edges between them — answering
  "what breaks if I change this?" and "what happens when this fires?", each
  hop with its evidence. Inferred claims wait for a human in a review queue.
- 🔄 **Stay fresh** without babysitting: it fills and refreshes itself.
- 🖥️ **Operate** it from an opt-in admin console: see what ran, queue syncs, edit sources, hold hand-written records.

### 🗺️ The big picture

How a question moves through `kb`: the scheduler writes the catalog and the
derived graph, the MCP server reads both, and the client reads the source
live -- `kb` itself never holds the document body.

```mermaid
flowchart LR
    S["📄 Sources<br/>Confluence · Jira · GitLab"] --> Y["⚙️ Scheduler<br/>sync + summarize"]
    Y --> C[("🗃️ Catalog<br/>Postgres")]
    Y -. "derived at sync" .-> G[("🕸️ Graph<br/>chunks + edges")]
    C --> M["🔌 MCP server<br/>kb_search · kb_get<br/>kb_entity · kb_related<br/>kb_impact · kb_trace"]
    G --> M
    M --> A["🤖 Client / agent"]
    A -. "reads live, as the user" .-> S
```

### ⏱️ How it stays fresh

Every freshness mechanism funnels through one path -- the figure shows the
fan-in, the paragraph below the rule.

```mermaid
flowchart LR
    I["🔁 Incremental runs<br/>on a cadence"] --> R{{"♻️ Reconcile"}}
    N["🌙 Nightly full pass<br/>catches deletions"] --> R
    Q["📥 Refresh queue<br/>entries people open"] --> R
    W["⚡ GitLab push events<br/>optional"] --> R
    R --> C[("🗃️ Catalog")]
```

Every freshness mechanism funnels through one path, so there is a single definition
of what an entry is.

📜 The specifications are under [`specs/`](specs/) — one directory per
capability — and the [constitution](.specify/memory/constitution.md) governs
this repository: every requirement has an id, every implemented one has a test
claiming it, and the suite fails if that stops being true.

---

## 🚀 Run it

Docker is all you need; the compose file brings its own Postgres.

```bash
cp .env.example .env        # set POSTGRES_PASSWORD and READER_PASSWORD
                            # (openssl rand -hex 24); set OPENAI_* too
docker compose up -d --build
docker compose --profile cli run --rm kb-cli check
```

`docker compose up` runs `kb init` first (database roles, schema, grants, and
`config/sources.yaml` from a template if you have none), then starts the MCP server
at `http://127.0.0.1:8322/mcp` and the scheduler.

### 🧭 First sync

```bash
docker compose --profile cli run --rm kb-cli discover --write   # propose sources, disabled
$EDITOR config/sources.yaml                                     # enable the ones that belong
docker compose --profile cli run --rm kb-cli sync --source <id>
docker compose --profile cli run --rm kb-cli status
```

📖 Next: the [deployment runbook](docs/RUNBOOK.md), the
[operator's guide](docs/OPERATOR_GUIDE.md) and every variable in
[`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

> [!WARNING]
> **Authentication on the MCP endpoint is opt-in.** With no OIDC configuration
> it is published on loopback only, and every caller is anonymous: it sees only
> sources with no `groups:`. With it, every request needs a valid provider
> token ([`specs/005-auth-visibility/`](specs/005-auth-visibility/)). Do not
> widen `MCP_BIND` without something in front of it, either way.

---

## 🧰 What it exposes

| 🔧 Tool | 📝 What it does |
|---|---|
| `kb_search` | Finds which documents answer a question. Takes the question as written (`queries`) and rewritten in the catalog's language (`catalog_queries`); returns hits with a `fetch` field naming the call that reads the real document |
| `kb_get` | Everything the catalog knows about one entry, and, for a source that opts in to keeping text, the document itself, page by page |
| `kb_entity` | "What is X?" — one named thing's aliases and the entries describing it, grouped by source, from stored data alone; can be the first call |
| `kb_related` | One entry's typed relations as bounded context, each with the provenance excerpt it was read from and a fetch hint for the other side |
| `kb_impact` | "What breaks if I change this?" — the structural blast radius of a route, endpoint or symbol over the code graph, each hop with the relation and evidence that connect it |
| `kb_trace` | "What happens when this fires?" — one event, topic or path traced through services, topics and teams, in either direction, from stored data alone |

All are **read-only**. The `kb` CLI (`init`, `check`, `status`, `search`, `get`,
`sync`, `sources`, `discover`, `override`, `gaps`, `graph rebuild`, `code rebuild`) prints one JSON document per command.

---

## 🛠️ Develop

Python 3.12+ and [`uv`](https://docs.astral.sh/uv/). The environment is built from `uv.lock`:

```bash
uv sync
uv run pytest                      # no services needed
```

🐘 The Postgres-backed tests skip unless they have a database. Give them a throwaway one:

```bash
docker compose -f compose.test.yaml up -d --wait
TEST_DATABASE_URL=postgresql://postgres:kbtest@127.0.0.1:55432/kb_test uv run pytest
docker compose -f compose.test.yaml down
```

🎭 `e2e/run.py` runs the console, the scheduler and the MCP server as real processes
against a throwaway database and a browser (see [`e2e/README.md`](e2e/README.md)).
It is not part of `pytest`.

---

## 🗂️ Layout

```
src/kb/
  domain/          🧠 pure rules: entries, text normalization, ranking, merging, visibility, code graph
  application/     🎯 use cases + ports (Protocols); no I/O
  adapters/
    outbound/      🔌 Postgres, the source kinds, the code extractor, the summarizer, source-file editing, `kb init`
    inbound/       🚪 cli, mcp_server, scheduler, webhook, admin/ (the console's API)
  resources/       📄 the sources.yaml template
frontend/          🖥️ the admin console's web app (built into its own image only)
specs/             📜 the requirements, one directory per capability; source of truth
docs/              📚 RUNBOOK.md, OPERATOR_GUIDE.md, CONFIGURATION.md, SSO.md
tests/  e2e/       ✅ unit + integration tests; the end-to-end run
compose.yaml  compose.test.yaml  Dockerfile  .env.example
```

Dependencies point inward only: `adapters → application → domain`. A test
(`tests/test_boundaries.py`) fails if `domain/` or `application/` imports a database
driver, HTTP client or anything that does I/O.

🤝 [`AGENTS.md`](AGENTS.md) has the conventions for working in it.

---

## 🐳 Images

One Dockerfile, two targets, one environment resolved from `uv.lock`:

| 🏷️ Image | 📦 Contents |
|---|---|
| `kb` | The MCP server, scheduler, webhook receiver and CLI. No Node toolchain. |
| `kb-admin` | The same, plus the admin console's web app and its one extra dependency. Built only when you start the `admin` profile. |

---

<div align="center">

📜 [Specs](specs/) · 🚀 [Runbook](docs/RUNBOOK.md) · 📖 [Operator guide](docs/OPERATOR_GUIDE.md) · ⚙️ [Configuration](docs/CONFIGURATION.md) · 🎭 [End-to-end](e2e/README.md) · 🤝 [Agent conventions](AGENTS.md)

<sub>Built so the catalog finds it, and the source remains the truth. 🧭</sub>

</div>
