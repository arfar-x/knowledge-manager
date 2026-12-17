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
- 🔄 **Stay fresh** without babysitting: it fills and refreshes itself.
- 🖥️ **Operate** it from an opt-in admin console: see what ran, queue syncs, edit sources, hold hand-written records.

### 🗺️ The big picture

How a question moves through `kb`: the scheduler writes the catalog and the
derived graph, the MCP server reads both, and the client reads the source
live -- `kb` itself never holds the document body.

```plantuml
skinparam RectangleBackgroundColor #ffffff
skinparam RectangleBorderColor #787878
skinparam RectangleFontColor #1e1e1e
skinparam ComponentBackgroundColor #ffffff
skinparam ComponentBorderColor #787878
skinparam ComponentFontColor #1e1e1e
skinparam ClassBackgroundColor #ffffff
skinparam ClassBorderColor #787878
skinparam ClassFontColor #1e1e1e
skinparam UsecaseBackgroundColor #ffffff
skinparam UsecaseBorderColor #787878
skinparam UsecaseFontColor #1e1e1e
skinparam DatabaseBackgroundColor #ffffff
skinparam DatabaseBorderColor #787878
skinparam DatabaseFontColor #1e1e1e
skinparam NodeBackgroundColor #ffffff
skinparam NodeBorderColor #787878
skinparam NodeFontColor #1e1e1e
skinparam ActorBackgroundColor #ffffff
skinparam ActorBorderColor #787878
skinparam ActorFontColor #1e1e1e
skinparam StateBackgroundColor #ffffff
skinparam StateBorderColor #787878
skinparam StateFontColor #1e1e1e
skinparam ArtifactBackgroundColor #ffffff
skinparam ArtifactBorderColor #787878
skinparam ArtifactFontColor #1e1e1e
skinparam CloudBackgroundColor #ffffff
skinparam CloudBorderColor #787878
skinparam CloudFontColor #1e1e1e
skinparam FolderBackgroundColor #ffffff
skinparam FolderBorderColor #787878
skinparam FolderFontColor #1e1e1e
skinparam PackageBackgroundColor #ffffff
skinparam PackageBorderColor #787878
skinparam DefaultFontColor #1e1e1e
skinparam ArrowColor #787878
skinparam ArrowFontColor #1e1e1e
skinparam NoteBackgroundColor #e8e8e8
skinparam NoteBorderColor #787878
skinparam NoteFontColor #1e1e1e
skinparam stereotypeABackgroundColor #c8d4ed
skinparam stereotypeABorderColor #787878
skinparam stereotypeCBackgroundColor #c8d4ed
skinparam stereotypeCBorderColor #787878
skinparam stereotypeEBackgroundColor #c8d4ed
skinparam stereotypeEBorderColor #787878
skinparam stereotypeIBackgroundColor #c8d4ed
skinparam stereotypeIBorderColor #787878

left to right direction

rectangle "Sources\nConfluence · Jira · GitLab" as S
rectangle "Scheduler\nsync + summarize" as Y
database "Catalog\nPostgres" as C
database "Graph\nchunks + edges\n(derived at sync)" as G
rectangle "MCP server\nkb_search · kb_get\nkb_entity · kb_related" as M
actor "Client / agent" as A

S --> Y
Y --> C
Y ..> G : derived at sync
C --> M
G --> M
M --> A
A ..> S : reads live, as the user
```

### ⏱️ How it stays fresh

Every freshness mechanism funnels through one path -- the figure shows the
fan-in, the paragraph below the rule.

```plantuml
skinparam RectangleBackgroundColor #ffffff
skinparam RectangleBorderColor #787878
skinparam RectangleFontColor #1e1e1e
skinparam ComponentBackgroundColor #ffffff
skinparam ComponentBorderColor #787878
skinparam ComponentFontColor #1e1e1e
skinparam ClassBackgroundColor #ffffff
skinparam ClassBorderColor #787878
skinparam ClassFontColor #1e1e1e
skinparam UsecaseBackgroundColor #ffffff
skinparam UsecaseBorderColor #787878
skinparam UsecaseFontColor #1e1e1e
skinparam DatabaseBackgroundColor #ffffff
skinparam DatabaseBorderColor #787878
skinparam DatabaseFontColor #1e1e1e
skinparam NodeBackgroundColor #ffffff
skinparam NodeBorderColor #787878
skinparam NodeFontColor #1e1e1e
skinparam ActorBackgroundColor #ffffff
skinparam ActorBorderColor #787878
skinparam ActorFontColor #1e1e1e
skinparam StateBackgroundColor #ffffff
skinparam StateBorderColor #787878
skinparam StateFontColor #1e1e1e
skinparam ArtifactBackgroundColor #ffffff
skinparam ArtifactBorderColor #787878
skinparam ArtifactFontColor #1e1e1e
skinparam CloudBackgroundColor #ffffff
skinparam CloudBorderColor #787878
skinparam CloudFontColor #1e1e1e
skinparam FolderBackgroundColor #ffffff
skinparam FolderBorderColor #787878
skinparam FolderFontColor #1e1e1e
skinparam PackageBackgroundColor #ffffff
skinparam PackageBorderColor #787878
skinparam DefaultFontColor #1e1e1e
skinparam ArrowColor #787878
skinparam ArrowFontColor #1e1e1e
skinparam NoteBackgroundColor #e8e8e8
skinparam NoteBorderColor #787878
skinparam NoteFontColor #1e1e1e
skinparam stereotypeABackgroundColor #c8d4ed
skinparam stereotypeABorderColor #787878
skinparam stereotypeCBackgroundColor #c8d4ed
skinparam stereotypeCBorderColor #787878
skinparam stereotypeEBackgroundColor #c8d4ed
skinparam stereotypeEBorderColor #787878
skinparam stereotypeIBackgroundColor #c8d4ed
skinparam stereotypeIBorderColor #787878

rectangle "Incremental runs\non a cadence" as I
rectangle "Nightly full pass\ncatches deletions" as N
rectangle "Refresh queue\nentries people open" as Q
rectangle "GitLab push events\noptional" as W
rectangle "Reconcile\nthe single write funnel" as R
database "Catalog" as C

I --> R
N --> R
Q --> R
W --> R
R --> C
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

📖 Next: the [operator's guide](docs/OPERATOR_GUIDE.md) and every variable in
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

All are **read-only**. The `kb` CLI (`init`, `check`, `status`, `search`, `get`,
`sync`, `sources`, `discover`, `override`, `gaps`, `graph rebuild`) prints one JSON document per command.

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
  domain/          🧠 pure rules: entries, text normalization, ranking, merging, visibility
  application/     🎯 use cases + ports (Protocols); no I/O
  adapters/
    outbound/      🔌 Postgres, the source kinds, the summarizer, source-file editing, `kb init`
    inbound/       🚪 cli, mcp_server, scheduler, webhook, admin/ (the console's API)
  resources/       📄 the sources.yaml template
frontend/          🖥️ the admin console's web app (built into its own image only)
specs/             📜 the requirements, one directory per capability; source of truth
docs/              📚 OPERATOR_GUIDE.md, CONFIGURATION.md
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

📜 [Specs](specs/) · 📖 [Operator guide](docs/OPERATOR_GUIDE.md) · ⚙️ [Configuration](docs/CONFIGURATION.md) · 🎭 [End-to-end](e2e/README.md) · 🤝 [Agent conventions](AGENTS.md)

<sub>Built so the catalog finds it, and the source remains the truth. 🧭</sub>

</div>
