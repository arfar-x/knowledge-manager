# Contract: The Source Configuration File (`sources.yaml`)

The contract for `config/sources.yaml` — the file that says *what* to
catalog. Credentials are only ever *named* here (`token_env:`), never
written. `kb init` writes it from the shipped template when it is missing
and never touches one that exists. The file is what the scheduler reads and
always wins over the database copy (FR-CFG-12).

## Shape

```yaml
approved: true                   # FR-CFG-05; SOURCES_APPROVED overrides it
defaults:
  raw_content_max_bytes: 10485760  # FR-CNT-07; per document
  mechanisms:                    # FR-CFG-07
    incremental:   { enabled: true,  every: 15m }
    full_scrape:   { enabled: true,  at: "03:00" }
    webhook:       { enabled: false }
    lazy_refresh:  { enabled: true,  stale_after: 24h }
sources:
  - id: confluence-eng
    kind: confluence
    enabled: true
    spaces: [ENG, PRODUCT, BIZ]
    type_from_labels: { kb-glossary: term, kb-product: product, kb-team: team }
    exclude_labels: [archive, draft]

  - id: gitlab-platform
    kind: gitlab
    enabled: true
    base_url: ${GITLAB_BASE_URL}          # FR-CFG-01
    token_env: GITLAB_TOKEN               # FR-CFG-04
    store_raw_content: true               # FR-CNT-01; readable by every catalog user
    mechanisms:
      webhook: { enabled: ${GITLAB_WEBHOOK_ENABLED:-false} }
    projects:
      - path: media-service               # a directory inside a larger repo
        scopes:
          - { dir: docs/ADRs, type: spec, tags: [adr] }
      - path: platform/specs              # a whole repo
        scopes: [{ dir: ".", type: spec }]
      - path: payments/core
        ref: main
        scopes:
          - dir: docs
            patterns: ["**/*.md", "**/*.mdx"]
            exclude: ["**/CHANGELOG.md"]

  - id: jira-product
    kind: jira
    enabled: true
    jql: 'project in (PAY, CHK) AND issuetype = Epic'
```

## Top level

| Key | Type | Default | Rules |
|---|---|---|---|
| `approved` | boolean | `true` | The coarse switch: turning it off stops every source syncing at once. `SOURCES_APPROVED` in the environment wins over the file; every reader reports which one it used (FR-CFG-05). `SOURCES_APPROVED` accepts `1/true/yes/on` and `0/false/no/off` (case-insensitive); any other value is a configuration error. |
| `defaults` | object | empty | Deployment-wide defaults. `mechanisms` and `raw_content_max_bytes` only. `groups`, `roles` and `store_raw_content` are refused here by name (they are per-source decisions). |
| `sources` | list | empty | The configured sources. Ids are unique without regard to case; `form` is reserved without regard to case (FR-CFG-15). Unknown keys are rejected. |

## `${VAR}` interpolation (FR-CFG-01..04)

- `${VAR}` and `${VAR:-default}` work anywhere in the file, for any
  variable, with no predefined set — resolved before YAML parsing, so a
  variable may supply a value, a list item, or a whole block.
- Comments are left alone: a `${VAR}` written in a comment (including the
  one in the file's own header) is never resolved.
- An unset `${VAR}` with no default is a configuration error naming the
  file, the line and the variable.
- Interpolated values are coerced to the type the field expects
  (`enabled: ${X:-false}` is a boolean, not the string `"false"`).
- The admin console reads the file *leniently*: a variable with neither a
  value nor a default is left as written, because the console holds no
  source credentials. The scheduler never reads leniently; it is the
  authority on whether the file is complete.

## Mechanisms (FR-CFG-07)

Each of `incremental`, `full_scrape`, `webhook`, `lazy_refresh` carries:

| Key | Applies to | Meaning |
|---|---|---|
| `enabled` | all | Whether the mechanism runs for this source. A source's block wins field by field over `defaults.mechanisms`, so overriding one switch does not reset the rest. |
| `every` | `incremental` | Cadence as a duration: `30s`, `15m`, `6h`, `1d` (a number with unit; empty falls back to the default; an unparseable value is an error). |
| `at` | `full_scrape` | Time of day, `HH:MM`, in the deployment's own timezone (FR-SCH-06). |
| `stale_after` | `lazy_refresh` | How long an entry may go unverified before a read treats it as stale (`24h`). Displayed by the console; the query path uses the deployment-wide setting (a known defect, see the spec). |

## Common source fields

| Key | Type | Default | Rules |
|---|---|---|---|
| `id` | text | required | `^[A-Za-z0-9][A-Za-z0-9._-]*$`; `form` reserved (case-insensitive); becomes part of every entry id, so it is lowercased into a shared namespace — hence case-insensitive uniqueness (FR-CFG-15). |
| `kind` | one of `confluence`, `jira`, `gitlab` | required | Discriminator. |
| `enabled` | boolean | `false` | Every source starts disabled; discovery proposes candidates disabled (FR-CFG-06). Opt in by hand. |
| `mechanisms` | object | empty | Per-source mechanism overrides. |
| `store_raw_content` | boolean | `false` | Keep each document's text (FR-CNT-01). Per source only — refused under `defaults`. |
| `groups` | list of text | empty | Who may see this source's entries by group (capability 005). Refused under `defaults`. |
| `roles` | list of text | empty | Who may see this source's entries by role (capability 005). Refused under `defaults`. |
| `raw_content_max_bytes` | integer | from `defaults` | At least 1 KB. Overrides the deployment default for this source. |

Group and role names: non-empty, at most 128 characters, no comma, no
control character, no duplicates (FR-VIS-02).

## Confluence source

| Key | Type | Default | Rules |
|---|---|---|---|
| `spaces` | list of text | empty | The spaces to read (FR-SRC-01). An empty list omits the space filter and reads every page the account can see (a known defect, see the spec). |
| `type_from_labels` | map label → entry type | empty | A page labelled with a key becomes that entry type (FR-SRC-01). A value that is not a valid entry type raises while documents are being listed, failing the whole run (a known defect, see the spec). |
| `exclude_labels` | list of text | empty | Pages carrying any of these labels are not read (FR-SRC-01). |

## Jira source

| Key | Type | Default | Rules |
|---|---|---|---|
| `jql` | text | required, non-empty | Documents selected by the query (FR-SRC-02). |

## GitLab source

| Key | Type | Default | Rules |
|---|---|---|---|
| `base_url` | text | required, non-empty | The instance's base URL, typically `${GITLAB_BASE_URL}`. |
| `token_env` | text | `GITLAB_TOKEN` | The NAME of the variable holding the token — never the token (FR-CFG-04). Must be shaped like a variable name (`^[A-Za-z_][A-Za-z0-9_]*$`); a pasted secret is refused. |
| `projects` | list | empty | Each project: `path` (required), `ref` (optional; defaults to the project's default branch), `scopes` (defaults to one whole-repo scope). |

Each scope:

| Key | Type | Default | Rules |
|---|---|---|---|
| `dir` | text | `"."` | A directory walked recursively; `"."` means the whole repository (FR-SRC-03). |
| `patterns` | list of glob text | `["**/*.md"]` | Files to read. |
| `exclude` | list of glob text | empty | Files to skip. |
| `type` | entry type or none | none | Inherited by every entry beneath the scope. An invalid value raises while documents are being read, failing the whole run (a known defect, see the spec). |
| `tags` | list of text | empty | Inherited by every entry beneath the scope. |

## Validation order

1. `${VAR}` interpolation (comments skipped); an unset variable with no
   default fails here, naming file, line, variable.
2. YAML parsing; a syntax error fails here, naming the line.
3. Renamed-key check: `reviewed` is refused with guidance to rename it to
   `approved` (the meaning changed: it now defaults to true and the
   environment can override it).
4. Per-source-only check: `groups`, `roles`, `store_raw_content` under
   `defaults` fail here by name.
5. `SOURCES_APPROVED` applied over the document, with its origin recorded.
6. Model validation: field types, id rules, name rules, case-insensitive id
   uniqueness. Every problem is reported in one error.

## Writing the file

- A write is verified by reading the file back; a write that cannot be
  completed or does not read back as written puts the previous content back
  and reports the failure (FR-CFG-13).
- Console edits preserve comments and `${VAR}` placeholders, never write a
  resolved value, and never accept a literal credential where a variable
  name is expected (FR-CFG-11).
- Every change is kept as a revision — what, when, before and after — and a
  hand edit is detected and recorded the same way (FR-CFG-12).