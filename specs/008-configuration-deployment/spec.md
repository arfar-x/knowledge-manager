# Feature Specification: Configuration and Deployment

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

How the pieces are configured and put together: one module reads the process
environment and nothing else does; every variable is documented where it is
used; the query path receives an explicit list of variables and no env file,
so it can see neither the owner database credential nor any source
credential; the deployment is a set of compose services and two images, and
the repository is self-contained — nothing in it names or depends on
whatever deploys it.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Configure a deployment from one env file (Priority: P1)

The operator copies `.env.example` to `.env` and sets the passwords and the
variables they need. Every variable the code reads that compose and the
Dockerfile do not set themselves is documented there, commented, with what
breaks if it is wrong. Configuration is read in exactly one place — the
configuration module — and every other module receives a value, or a mapping
obtained from that place, as an argument. A new variable is five places:
the configuration module, the example file, the configuration reference, the
compose file for the roles that should see it, and a test.

**Why this priority**: One reader of the environment is what makes "which
service sees what" answerable at all.

**Independent Test**: Grep the source for environment reads outside the
configuration module; verify none. Verify every variable the code reads is
in `.env.example` unless compose or the Dockerfile sets it.

**Acceptance Scenarios**:

1. **Given** the source tree, **when** it is scanned for environment reads,
   **then** only the configuration module reads the process environment;
   every other module takes values or a mapping as arguments (NFR-CFG-01).
2. **Given** every variable the code reads, **when** `.env.example` is
   checked, **then** each one compose and the Dockerfile do not set
   themselves is documented there (NFR-CFG-02).

---

### User Story 2 - The query path sees the least possible (Priority: P1)

The MCP service receives an explicit list of variables and no env file: it
can see neither the owner database credential nor any source credential.
Only the services that sync (scheduler, CLI, webhook receiver) may be given
the env file. The console is deliberately given no env file either — it is
handed exactly its own variables, so no source credential ever reaches a
web-facing process.

**Why this priority**: A source credential reachable from the query path is
the failure this layout prevents.

**Independent Test**: Inspect the compose file: the MCP service has an
explicit environment list and no `env_file`; the admin service likewise;
only the sync services carry `env_file: .env`.

**Acceptance Scenarios**:

1. **Given** the MCP service, **when** its compose definition is read,
   **then** it receives exactly `DATABASE_URL`, `MCP_HOST`, `MCP_PORT`,
   `SUMMARY_LANGUAGES` (plus the OIDC variables, by name) and no env file
   (NFR-CFG-03).
2. **Given** every service, **when** env files are checked, **then** only
   the sync services — scheduler, CLI, webhook — carry one (NFR-CFG-04).

---

### User Story 3 - Run the stack with published surfaces where they belong (Priority: P1)

The MCP server is published on a loopback address unless the operator widens
the bind, and it is the only service that publishes the catalog. Scheduled
work runs in its own service, not inside the MCP server. The webhook
receiver is a separate component on a private interface. The console is its
own service, off unless its compose profile is enabled, published only on
loopback by default, given no source credentials and no env file, and
connected as its own least-privilege role.

**Why this priority**: Each published surface is an attack surface; the
default is closed everywhere and widened by the operator, by name.

**Independent Test**: Bring the stack up with no profiles; verify only the
database and the MCP server exist, MCP is on loopback, and widening
`MCP_BIND` is the only change needed to publish it.

**Acceptance Scenarios**:

1. **Given** the stack, **when** it is up, **then** the MCP server is the
   only service publishing the catalog, on loopback unless `MCP_BIND` is
   widened, and every other service except the webhook receiver and the
   console publishes nothing (NFR-DEP-02).
2. **Given** a full scrape running, **when** a search arrives, **then** the
   search does not wait behind it: scheduled work is its own service
   (NFR-DEP-03).
3. **Given** the webhook receiver, **when** it runs, **then** it is a
   separate component on a private interface (NFR-DEP-04).
4. **Given** the console profile enabled, **when** it runs, **then** it is
   off-able, loopback-published by default, credential-free and
   least-privilege (NFR-DEP-08).

---

### User Story 4 - Two images, neither carrying the other's extras (Priority: P2)

The default image carries the server, the scheduler, the CLI and the webhook
receiver. The console is its own image, built from its own Dockerfile
target, so the default image carries neither the console's web app nor its
extra dependency.

**Why this priority**: The console's dependencies (the round-trip YAML
editor, the SSO libraries) are exactly what the query path must not carry.

**Independent Test**: Build both images; verify the default image contains
no frontend assets and no console-only packages, and the admin image is
built from its own target.

**Acceptance Scenarios**:

1. **Given** the Dockerfile targets, **when** the images are built, **then**
   the console is its own image from its own target (NFR-DEP-11).

---

### User Story 5 - Deploy without naming the deployer (Priority: P2)

The repository is self-contained: compose services, schema, configuration
template, operator guide and specs all live in it, and nothing in it names
or depends on any project that deploys it. A deployment guard fails the
build if a parent project's name or stack creeps in. The guard draws one
line: the deployer's own projects are couplings, named nowhere; a supported
identity provider is an integration, so operator material -- the docs, the
provisioning scripts, their tests -- may name it, while service code,
configuration templates and deployment files may not.

**Why this priority**: The service handles credentials for whatever deploys
it; a name in the repo is a coupling the guard exists to prevent.

**Independent Test**: Add a file naming the parent project's stack; verify
the guard fails; remove it; verify it passes.

**Acceptance Scenarios**:

1. **Given** any tracked file, **when** the guard runs, **then** nothing
   names or depends on the project that deploys this one (NFR-CFG-05).

### Edge Cases

- The MCP server binds loopback unless `MCP_HOST` says otherwise, and the
  compose port bind defaults to loopback unless `MCP_BIND` is widened — the
  app-level and deployment-level switches are two variables with one
  behavior (NFR-CFG-06, NFR-DEP-02).
- The console runs as root by default (it must rewrite a host-owned file);
  `CONTAINER_USER` sets it to the file's owner to run unprivileged.
- The console's `ADMIN_TOKEN` guard is interpolated by compose for every
  service, so it uses an empty default that the console itself refuses at
  startup — a `:?` guard would break `up` for everyone who has not enabled
  the (opt-in) console.
- `SOURCES_FILE`'s code default (`/opt/config/sources.yaml`) differs from
  the path every compose service actually uses (`/opt/kb/config/sources.yaml`,
  set explicitly) — the default only matters outside compose (KD-002).
- A new variable's five places are only half machine-checked: a test proves
  the `.env.example` place; the other four are convention (KD-003).

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### Deployment — `NFR-DEP` (deployment-owned rows)

| id | Requirement | Status |
|---|---|---|
| NFR-DEP-02 | The MCP server MUST be published on a loopback address unless the operator widens `MCP_BIND`, and MUST be the only service in the deployment that publishes the catalog. Every other service except the webhook receiver and the console MUST publish nothing. | done |
| NFR-DEP-03 | Scheduled work MUST run in its own service, not inside the MCP server. | done |
| NFR-DEP-04 | The webhook receiver MUST be a separate component on a private interface. | done |
| NFR-DEP-08 | The admin console MUST be its own service, off unless its compose profile is enabled, published only on a loopback address by default, given no source credentials and no `env_file`, and connected as its own least-privilege role (FR-ADM-04). | done |
| NFR-DEP-11 | The admin console MUST be its own image, built from its own Dockerfile target, so the default image carries neither the console's web app nor its extra dependency. | done |

### Configuration — `NFR-CFG`

| id | Requirement | Status |
|---|---|---|
| NFR-CFG-01 | Only `src/kb/config.py` may read the process environment. Every other module receives a value, or a mapping obtained from it, as an argument. | done |
| NFR-CFG-02 | `.env.example` MUST document every variable the code reads that compose and the Dockerfile do not set themselves. | done |
| NFR-CFG-03 | The query path (`kb-mcp`) MUST receive an explicit list of variables and no env file, so it can see neither the owner database credential nor any source credential. The list is `DATABASE_URL`, `MCP_HOST`, `MCP_PORT` and `SUMMARY_LANGUAGES`. | done |
| NFR-CFG-04 | Only the services that sync (`kb-scheduler`, `kb-cli`, `kb-webhook`) MAY be given the env file. | done |
| NFR-CFG-05 | The repository MUST be self-contained: compose services, schema, configuration template, operator guide and spec all live in it, and nothing in it names or depends on any project that deploys it. Documenting a supported identity provider is not a coupling: operator material (the docs, the provisioning scripts, their tests) MAY name one; service code, configuration templates and deployment files MUST NOT, so kb keeps working with any OIDC provider. | done |
| NFR-CFG-06 | The MCP server MUST bind loopback unless `MCP_HOST` says otherwise, and `MCP_BIND` MUST default to loopback. | done |

### Key Entities

- **Settings class**: one per kind of process (`Settings`,
  `ProvisionSettings`, `WebhookSettings`, `AdminSettings`), so each states
  what it needs — all read from the environment in the one module.
- **Compose service**: one per process role; profiles gate the optional
  ones (CLI, webhook, console).
- **Image target**: `server` (default) and `admin` (console), from one
  Dockerfile with a shared base.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A scan of the source finds environment reads in exactly one
  module (NFR-CFG-01).
- **SC-002**: The MCP service's compose definition contains no `env_file`
  and no variable that is a source credential or the owner database
  credential (NFR-CFG-03, NFR-CFG-04).
- **SC-003**: With no profiles enabled, the stack publishes only the MCP
  server, on loopback (NFR-DEP-02).
- **SC-004**: The default image contains no console-only dependency and no
  frontend assets (NFR-DEP-11).

## Assumptions

- A deployment is single-host compose; the repository assumes nothing about
  multi-host orchestration, TLS termination or secret management beyond the
  env file and the loopback defaults.
- The deployment guard (the test that fails on a parent project's name) is
  the enforcement of NFR-CFG-05; the vocabulary rule is part of every
  change's acceptance.
- The five-places rule for a new variable is a convention enforced by
  review, with only the `.env.example` place machine-checked (KD-003).

## Known Defects and Gaps

### Defects

- **KD-001** (NFR-CFG-03): The requirement's literal list — `DATABASE_URL`,
  `MCP_HOST`, `MCP_PORT`, `SUMMARY_LANGUAGES` — is stale: compose also hands
  the MCP service the three OIDC variables by name. The intent holds (an
  explicit list, no env file, no source credential), and the row is kept
  verbatim; the deployment matches the intent, not the literal list. Status:
  Accepted as current behavior (stale requirement text).
- **KD-002** (configuration defaults): `SOURCES_FILE`'s code default
  (`/opt/config/sources.yaml`) differs from the path every compose service
  sets explicitly (`/opt/kb/config/sources.yaml`). The default is never
  used under compose; outside it, the default points at a path nothing
  creates. Expected: one path, or a default that exists. Status: Accepted
  as current behavior.
- **KD-003** (NFR-CFG-02 mechanics): The five-places rule for a new
  variable is only half enforced — a test proves the `.env.example` place;
  the configuration module, the reference doc, the compose file and the
  per-variable test are convention. Status: Accepted as current behavior.

### Gaps

- **GAP-001** (User Story 3): No TLS termination is part of the stack; the
  console and a widened MCP bind expect a reverse proxy in front, and the
  guidance lives in comments and the operator guide rather than in the
  deployment. Status: Accepted.
- **GAP-002** (User Story 1): There is no CI, linter or formatter configured
  in the repository; the quality gate is the test suite. Status: Accepted.