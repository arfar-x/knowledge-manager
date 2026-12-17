# Feature Specification: Authentication and Visibility

**Created**: 2026-12-17

**Status**: Accepted

**Input**: Existing system behavior

Who may see what, and who is asking. Visibility is a coarse per-source rule
— unrestricted, or named groups, or named roles that gate — applied in the
query before anything a caller can observe. Authentication is opt-in: with
OIDC configured the MCP front verifies provider tokens locally; without it
every caller is anonymous. The console's provider login is the same model at
the operator's door. The decisions behind both are in [research.md](research.md);
the entities in [data-model.md](data-model.md).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A restricted source is visible to exactly the named people (Priority: P1)

An operator marks a source with the groups (or roles) allowed to see it. A
caller sharing one of them sees its entries in search and reads them; a
caller who does not gets the same answer as for an id that does not exist —
in search, in direct read, and in the stored text. The test runs in the
query, so a restricted entry consumes no result slot and leaks nothing
through counts.

**Why this priority**: Sharing is the service's permission surface; the
fail-closed rule is what makes marking a source safe.

**Independent Test**: Mark one source with a group and one with a role;
search and read as a caller in each, as a caller in neither, and as an
anonymous caller; verify the unrestricted source is always visible and the
restricted ones only where named.

**Acceptance Scenarios**:

1. **Given** a source with neither `groups` nor `roles`, **when** any caller
   searches, **then** its entries are visible to every caller, including
   callers with no group information (FR-VIS-01).
2. **Given** a source with no `source_visibility` row, **when** any caller
   searches or reads, **then** it is invisible to every caller (FR-VIS-04).
3. **Given** a caller who shares no group and holds no role, **when** they
   read a restricted entry, **then** the answer is the same as for an id
   that does not exist (FR-VIS-08), and the same for its stored text
   (FR-VIS-09).
4. **Given** a restricted entry, **when** a caller who cannot see it
   searches, **then** it appears nowhere and consumes no result slot
   (FR-VIS-07).

---

### User Story 2 - The scheduler keeps the declarations true (Priority: P1)

The scheduler records each source's groups and roles in the visibility table
at the start of every run that touches the source, before writing any of its
entries, and when a configuration change is applied. A row outlives the
source's removal from the configuration while the source still has live
entries — switching a source off never exposes it — and is deleted when none
remain.

**Why this priority**: The rule is only as good as the rows it reads; a
stale row is a leak or a lockout.

**Independent Test**: Sync a source; remove it from the configuration while
its entries are live; verify the row survives and the entries stay invisible
to non-members; retire its entries; verify the row is deleted.

**Acceptance Scenarios**:

1. **Given** a source sync, **when** the run starts, **then** its visibility
   row is recorded before any of its entries are written (FR-VIS-03).
2. **Given** a source removed from the configuration with live entries,
   **when** the next run happens, **then** its visibility row survives
   (FR-VIS-05).
3. **Given** a group name with a comma, over 128 characters, empty, or with
   a control character, **when** the configuration is loaded, **then** it is
   refused (FR-VIS-02), as is `groups` under `defaults` (FR-VIS-02) and
   `roles` under `defaults` (FR-VIS-13).

---

### User Story 3 - Agents authenticate as named people (Priority: P1)

With `OIDC_ISSUER` and `OIDC_AUDIENCE` set, every MCP request carries a
bearer token verified locally: signature against the issuer's cached key set,
issuer equality, audience membership, expiry. A missing, invalid or expired
token is refused with an authentication error — no tool runs, and the
request is not treated as anonymous. A verified token's groups become the
caller's groups exactly as emitted; the visibility rule applies unchanged.

**Why this priority**: This is what turns the catalog from "anonymous on
loopback" into a shared organizational resource.

**Independent Test**: Enable auth against a scripted provider; call a tool
with no token, an expired one, one signed for another audience, and a valid
one; verify the first three are refused by class and the fourth searches
with the token's groups.

**Acceptance Scenarios**:

1. **Given** both OIDC variables set, **when** a request arrives without a
   valid token, **then** it is refused with an authentication error: no tool
   runs and the request is not treated as anonymous (FR-AUTH-03).
2. **Given** a valid token, **when** it is mapped, **then** its groups and
   roles become the caller's exactly as emitted, without normalization
   (FR-AUTH-04, FR-AUTH-05).
3. **Given** a token whose claims cannot be mapped, **when** the resolver
   runs, **then** the caller is treated as anonymous and the failure is
   logged — the request is not failed (FR-AUTH-06, FR-VIS-11).
4. **Given** any verification failure, **when** it is reported, **then** it
   is reported by class — expired, bad signature, wrong issuer or audience —
   and no response, log line or error message carries the token's value
   (FR-AUTH-07).

---

### User Story 4 - OAuth-capable clients discover the provider (Priority: P2)

With the server's public URL configured alongside the issuer, the MCP server
advertises protected-resource metadata (RFC 9728), so OAuth-capable clients
discover the authorization server and run the authorization-code flow against
a public client the operator registered once. Without the public URL, token
verification and refusal still work for clients that send a fixed token.

**Why this priority**: Convenience for OAuth clients; the fixed-token path
works without it.

**Independent Test**: Configure the public URL; make an unauthenticated call;
verify the refusal carries the metadata that leads the client to the
authorization server.

**Acceptance Scenarios**:

1. **Given** a public URL configured, **when** a client asks for
   protection metadata, **then** the server advertises it (RFC 9728) and the
   client can discover the authorization server (FR-AUTH-08).
2. **Given** no public URL, **when** a fixed-token client calls, **then**
   verification and refusal work exactly as in User Story 3 (FR-AUTH-08).

---

### User Story 5 - The console logs in through the provider (Priority: P2)

With the console's SSO variables set, the console's login is the provider:
authorization-code flow with PKCE; the session cookie is issued from the
verified result; only callers holding the `admin` role reach it, and the
shared admin token stops working. The login verifies the id_token's
signature, issuer, audience, nonce and expiry — a token failing any of them
opens nothing.

**Why this priority**: The console is the operator's door; its auth model is
the same Caller model, at the operator's scale.

**Independent Test**: Configure SSO against a scripted provider; sign in as
an `admin` user and as a non-admin user; verify the first reaches the
console and the second is refused with a clear page; verify the shared token
matches nothing any more.

**Acceptance Scenarios**:

1. **Given** SSO live, **when** a caller without the `admin` role signs in,
   **then** they are refused with a clear page and reach nothing (FR-AUTH-09).
2. **Given** SSO live, **when** the shared admin token is presented, **then**
   it stops working (FR-AUTH-09).
3. **Given** an id_token failing signature, issuer, audience, nonce or
   expiry, **when** the callback verifies it, **then** nothing opens
   (FR-AUTH-09).

### Edge Cases

- A resolver that raises never fails the request: the caller is anonymous
  and the failure is logged (FR-VIS-11) — fail closed, but never fail the
  turn.
- A claim present with the wrong shape raises inside the mapping — refused
  by class, logged, caller anonymous (FR-AUTH-06) — rather than a convention
  mismatch being absorbed in silence.
- Operator tools — CLI, scheduler, console — see every source regardless of
  groups (FR-VIS-12); the rule governs the MCP front only.
- With OIDC half-configured (issuer or audience alone) the server warns at
  startup and runs without authentication (FR-AUTH-01's "either absent").
- A token without an `exp` claim is accepted without expiry (KD-001); the
  expiry check compares with zero leeway (KD-002).
- Group names longer than 128 characters, containing commas or control
  characters, or empty, are filtered out of a token's claims — the same
  shape rule as configuration (FR-VIS-02).

## Requirements *(mandatory)*

Requirement keywords (**MUST**, **MUST NOT**, **SHOULD**, **MAY**) are used as
defined in RFC 2119. Ids are permanent: never reused or renumbered.

### Visibility — `FR-VIS`

| id | Requirement | Status |
|---|---|---|
| FR-VIS-01 | A source MAY carry `groups`, a list of group names. A source with neither `groups` nor `roles` (FR-VIS-13) is unrestricted: visible to every caller, including callers with no group information. | done |
| FR-VIS-02 | Each group MUST be a non-empty name of at most 128 characters with no comma and no control character, without duplicates. `groups` MUST be rejected under `defaults`. | done |
| FR-VIS-03 | The scheduler MUST record each source's visibility -- its `groups` and its `roles` -- in `source_visibility` at the start of every run that touches the source, before writing any of its entries, and when a configuration change is applied. | done |
| FR-VIS-04 | A source with no `source_visibility` row MUST be invisible to every caller. | done |
| FR-VIS-05 | A source's row MUST survive the source's removal from the configuration while it still has live entries, and be deleted when none remain. | done |
| FR-VIS-06 | Search and read use cases MUST take the caller's groups and roles (empty when unknown). An entry is visible when its source names roles and the caller holds one of them (FR-VIS-13), or when its source names no roles and is unrestricted or shares a group with the caller. | done |
| FR-VIS-07 | The visibility test MUST be applied in the query, before ranking, limits and counts, so a restricted entry affects nothing a caller can observe. | done |
| FR-VIS-08 | Reading an entry the caller cannot see MUST give the same answer as reading an id that does not exist. | done |
| FR-VIS-09 | Stored text (capability 001's stored text) MUST follow its entry: a caller who cannot see the entry cannot read its text, and gets the same answer as for a missing entry. | done |
| FR-VIS-10 | The MCP server MUST resolve who is asking through a function handed to it (`resolve_caller`). Without one, every caller MUST be anonymous: it sees only unrestricted sources. | done |
| FR-VIS-11 | A resolver that raises MUST NOT fail the request: the caller is treated as anonymous (fail closed) and the failure is logged. | done |
| FR-VIS-12 | The CLI, the scheduler and the admin console are operator tools and MUST see every source regardless of groups. | done |
| FR-VIS-13 | A source MAY carry `roles`, a list of role names that follow FR-VIS-02's shape rules; `roles` MUST be rejected under `defaults`. When a source's `roles` is non-empty, the source is visible only to a caller holding at least one of them and its `groups` are ignored for access (roles gate it); when `roles` is empty, the group rule of FR-VIS-06 applies. | done |

### Caller authentication — `FR-AUTH`

| id | Requirement | Status |
|---|---|---|
| FR-AUTH-01 | With `OIDC_ISSUER` and `OIDC_AUDIENCE` both set, the MCP server MUST require a valid bearer token on every request; with either absent, the server MUST behave exactly as FR-VIS-10 describes. | done |
| FR-AUTH-02 | A token MUST be verified locally: signature against the issuer's JWKS -- cached, refreshed on an unknown key id and on an interval -- with issuer equality, audience membership and expiry checked. No per-request network call MAY happen except a cache miss. | done |
| FR-AUTH-03 | A missing, invalid or expired token MUST be refused with an authentication error: no tool MUST run and the request MUST NOT be treated as anonymous. | done |
| FR-AUTH-04 | A verified token's groups MUST become the caller's groups exactly as the token emits them, without normalization; a token without a groups claim carries no groups. The visibility rule (FR-VIS-06, FR-VIS-07) applies unchanged. | done |
| FR-AUTH-05 | The caller's roles MUST be the token's `roles` claim, exactly as emitted; the operator guide documents how a deployment maps its provider's roles there. A caller holding the role `admin` MUST become an operator under FR-VIS-12's rule. | done |
| FR-AUTH-06 | A failure mapping a verified token to a caller MUST NOT fail the request: the caller is treated as anonymous (FR-VIS-11) and the failure is logged. | done |
| FR-AUTH-07 | No response, log line or error message MUST carry the value of a bearer token; a verification failure MUST be reported by class -- expired, bad signature, wrong issuer or audience -- never by echoing the token. | done |
| FR-AUTH-08 | With the server's public URL configured alongside the issuer, the server MUST advertise resource metadata (RFC 9728) so OAuth-capable clients can discover the authorization server; without it, token verification and refusal MUST still work for clients that send a fixed token. | done |
| FR-AUTH-09 | The admin console MUST offer login through the provider, and only callers holding the `admin` role MUST reach it; the shared admin token MUST stop working when SSO login is live. The console's login MUST verify the id_token's signature, issuer, audience, nonce and expiry, and a token failing any of them MUST open nothing. | done |

### Key Entities

Described in [data-model.md](data-model.md); terms per
[specs/glossary.md](../glossary.md).

- **Caller**: the groups, roles and operator flag a request speaks for;
  anonymous, member-of-groups, or operator.
- **Source access**: a source's declared `groups` and `roles`; the rule the
  query applies.
- **Visibility row**: the per-source declaration the query reads; recorded
  before entries are written, surviving removal while entries live.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A caller who cannot see a restricted source observes nothing
  of it: absent from search, no result slot consumed, reads and stored-text
  reads indistinguishable from a nonexistent id (FR-VIS-07..09).
- **SC-002**: With auth enabled, an unauthenticated or bad-token request is
  refused without any tool running, and the refusal names the failure class
  without the token's value (FR-AUTH-03, FR-AUTH-07).
- **SC-003**: Removing a source from the configuration while its entries are
  live changes nothing a caller can observe until its entries are retired
  (FR-VIS-05).

## Assumptions

- The organization runs an OIDC provider; the repository names none and
  assumes none beyond the generic variables (NFR-CFG-05).
- The deployment maps its provider's roles into a `roles` claim and its
  group mapper into the names `sources.yaml` uses — one convention each,
  verified per the operator guide.
- The MCP front's audience is registered in the provider as the resource
  identifier; tokens issued for another client are refused.
  [NEEDS CLARIFICATION] Should a token without an `exp` claim be refused?
  FR-AUTH-02 says "expiry checked"; the verifier checks expiry only when the
  claim is present (KD-001). Is accepting never-expiring tokens intentional,
  or a provider convention the deployment guarantees against?
- [NEEDS CLARIFICATION] The expiry comparison uses zero leeway. Is that
  intentional, or should a small clock-skew leeway be allowed?

## Known Defects and Gaps

### Defects

- **KD-001** (FR-AUTH-02): A token without an `exp` claim is accepted
  without any expiry — the verifier checks expiry only when the claim is
  present. A leaked never-expiring token stays valid forever. Expected:
  refuse tokens without `exp`, or record why accepting them is safe. Status:
  Scheduled for correction.
- **KD-002** (FR-AUTH-02): The expiry comparison uses zero leeway
  (`exp < now`), so a token expiring within the request's travel time can be
  refused at the server while still valid at the client. Status: Accepted as
  current behavior (see the clarification under Assumptions).

### Gaps

- **GAP-001** (User Story 3): No token revocation or refresh handling — the
  service is a resource server only; a revoked-but-unexpired token stays
  accepted until its `exp`. Status: Accepted.
- **GAP-002** (User Story 1): Visibility is coarse by design: no per-user or
  per-entry enforcement below source level, and no per-action permissions
  beyond the `admin` operator rule. Status: Accepted (C4).
- **GAP-003** (User Story 1): Source-level visibility cannot un-read mentions
  of invisible resources inside visible documents' text: a visible entry's
  summary — and the document itself, which the reader fetches live — can name
  an entity whose source the reader may not see. The catalog serves no hidden
  entry, chunk or edge; the residual words are what the visible source itself
  already carries, and a reader who may open the real page reads them there.
  Scrubbing would rewrite model-written summaries of documents the reader is
  allowed to read, making `kb` say less about them than the source does.
  Status: Accepted.