# Implementation Plan: Authentication and Visibility

**Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/005-auth-visibility/spec.md`

## Summary

Two cooperating pieces. Visibility: one domain rule (`can_see`, repeated
exactly in SQL), applied in the query before anything a caller can observe;
the scheduler records each source's declaration before touching its entries.
Authentication: the MCP front is a resource server — a replaceable auth
provider verifies provider tokens locally against the issuer's cached key
set, and a replaceable resolver maps verified claims to a `Caller`; the
console runs the same model through a browser flow gated on the `admin`
role. Both are opt-in: no configuration, anonymous callers and the shared
admin token, exactly as before.

## Technical Context

**Language/Version**: Python 3.12+

**Primary Dependencies**: the MCP framework's auth provider (verification
and refusal shape — no hand-rolled JWT code, no new dependency for the MCP
front); `requests` (the one startup discovery fetch); `authlib` +
`itsdangerous` + `joserfc` (the console's browser flow, session cookie, and
the error-class conversion — declared in the `admin` extra, reached only by
the console).

**Storage**: `source_visibility` rows in Postgres (schema owned by
capability 007); the console's session cookie signed with its own secret.

**Testing**: pytest. The visibility rule is proven as a pure function and
against the SQL predicate; auth is proven against a forged JWKS offline
(bad signature, wrong issuer/audience, expired) and through in-process HTTP
(a refusal without a token, group-bound search, admin visibility); the
console flow is driven with the three network points stubbed — the crypto
verification is the library's contract, not this suite's to re-prove.

**Target Platform**: The MCP listener (loopback by default); the console as
its own service off its compose profile.

**Project Type**: A domain rule, one outbound adapter (verification), and
inbound wiring (resolver, console flow).

**Performance Goals**: No per-request network call for verification except a
key-cache miss (FR-AUTH-02); the visibility predicate runs inside the
existing search query, costing it one join.

**Constraints**: Constitution VIII (fail closed) and XIII (credentials
named, never written; no token value in any response, log or error —
FR-AUTH-07). The deployed provider is never named in the repository
(NFR-CFG-05).

**Scale/Scope**: One verifier and one resolver per process; one console.

## Constitution Check

- **I. Dependencies point inward only**: the visibility rule is domain;
  authlib/auth live in adapters and the `admin` extra. Holds.
- **III. Validate at every boundary**: group/role names are shape-checked
  both in configuration and in claim mapping; a claim of the wrong shape
  raises and fails closed. Holds.
- **VIII. Fail Closed**: no visibility row → invisible; resolver raises →
  anonymous, logged; bad token → refusal, never anonymous. Holds.
- **XIII. Credentials Are Named, Never Written**: the admin token is retired
  when SSO is live; no token value is ever echoed (FR-AUTH-07). Holds.

One tracked deviation: the token verifier accepts a token without `exp`
(KD-001, scheduled for correction) — recorded in Complexity Tracking.

## Project Structure

### Documentation (this feature)

```text
specs/005-auth-visibility/
├── spec.md
├── plan.md                  # This file
├── data-model.md            # Caller, source access, visibility rows
└── research.md              # the decisions behind both fronts
```

### Source Code (repository root)

```text
src/kb/
├── domain/visibility.py         # the rule: group_problem, SourceAccess, Caller.can_see
├── adapters/
│   ├── outbound/oidc.py         # verifier wiring, claims → Caller, resolver
│   └── inbound/admin/
│       ├── sso.py               # the browser flow (authlib), admin-role gate
│       └── app.py               # session cookie, /api/session, route mounting
└── container.py                 # builds the auth provider only when configured

tests/
├── domain/                      # the rule, table-driven
├── adapters/test_mcp_auth.py    # forged-JWKS and in-process HTTP auth tests
└── adapters/test_admin_sso.py   # the flow with the network stubbed
```

**Structure Decision**: The rule lives in the domain because it is a rule;
everything that touches a provider is an adapter constructed in the
composition root.

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| Constitution VIII, bounded: a token without `exp` is accepted without expiry (KD-001) | The framework's verifier checks expiry only when the claim is present; the service inherits that behavior. | Refusing `exp`-less tokens at the resolver is the scheduled correction; it keeps the framework's verification untouched. |