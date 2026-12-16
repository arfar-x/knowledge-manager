# Data Model: Authentication and Visibility

The caller model, the visibility rule, and the rows that carry a source's
access declaration. The `source_visibility` table's DDL is owned by
capability 007; this document describes what it holds and the rules around
it. Terms follow `specs/glossary.md`.

## Caller

Who a request speaks for. Three kinds, one model:

| Field | Type | Meaning |
|---|---|---|
| `groups` | set of names | The groups the caller belongs to. From the token's `groups` claim exactly as emitted (FR-AUTH-04), minus names the visibility rule could never match anyway (FR-VIS-02's shape). A claim present with the wrong shape raises — the resolver then fails closed to anonymous, logged (FR-AUTH-06). |
| `roles` | set of names | The caller's roles, from the token's `roles` claim exactly as emitted (FR-AUTH-05), same shape filter. Nothing checks roles for access except the role-gating rule below and the operator rule. |
| `operator` | boolean | The CLI, the scheduler and the console are operator tools (FR-VIS-12); on the MCP front the role `admin` present at mapping time sets it. An operator sees every source. |

Constructors: anonymous (no group information — sees unrestricted sources
only), a member of some groups / holder of some roles, an operator tool.

`admin` is a fixed constant, not configurable: a configurable admin role
name is one a provider's editor can rename into someone else.

## Source access

What a source declares about who may see it: `groups` and `roles`, both
sets of names, both empty on an unrestricted source. Names follow FR-VIS-02's
shape rules — non-empty, at most 128 characters, no comma, no control
character, no duplicates — and the same check serves groups and roles.

## The visibility rule

One rule, stated once and repeated exactly in SQL:

```text
operator                        → may see
source names roles:             → visible iff caller holds one of them
                                  (the source's groups are ignored)
otherwise:                      → visible iff the source names no groups
                                  (unrestricted), or the caller shares
                                  a group
```

Consequences that the rule is built to guarantee:

- A source with no `source_visibility` row is invisible to every caller
  (FR-VIS-04) — the row is the declaration, and its absence is "not
  declared", which fails closed.
- The test applies in the query, before ranking, limits and counts
  (FR-VIS-07), so a restricted entry consumes no result slot and leaks
  nothing through counts.
- Reading an entry the caller cannot see answers exactly like reading an id
  that does not exist (FR-VIS-08), and stored text follows its entry
  (FR-VIS-09) — existence is not observable.

## Visibility rows

One row per configured source — enabled or not — carrying the source's
`groups` and `roles` and an update stamp. Written:

- at the start of every run that touches the source, before any of its
  entries are written (FR-VIS-03);
- when a configuration change is applied (FR-VIS-03).

Lifecycle rules:

- A row survives the source's removal from the configuration while the
  source still has live entries, and is deleted when none remain
  (FR-VIS-05) — switching a source off never exposes it, and retiring its
  entries stays a separate, visible step.
- A source with neither `groups` nor `roles` is unrestricted: visible to
  every caller, including callers with no group information (FR-VIS-01).

## Token verification state

Not stored — held by the verifier:

- The issuer's key set, cached, refreshed on an unknown key id and on an
  interval (FR-AUTH-02). No per-request network call except a cache miss.
- The issuer's discovery document, read once at startup to locate the key
  set; a provider that cannot answer is a startup failure naming the
  variable, not a first-request failure hours later.

## Session state (console)

When SSO login is live, the console's session cookie is signed with its own
secret (`ADMIN_SESSION_SECRET`); the shared admin token is neither a valid
bearer nor a valid cookie key any more (FR-AUTH-09). The flow's transient
state (PKCE verifier, nonce, redirect target) rides a separate short-lived
signed cookie; the crypto verification is the flow library's contract.

## Relationships

```text
Token (provider-issued) ──verified──▶ Claims ──mapped──▶ Caller
Caller ──can_see──▶ Source access (from source_visibility rows)
source_visibility 1──* Entry (via source_id)
```