# Research: Authentication and Visibility

Decisions behind capability 005, recorded from the design work that produced
it. The OIDC design document that carried these was retired when
`specs/` became the source of truth; its decisions live here.

## Caller authentication on the MCP front

### Context

The MCP front originally carried no authentication: the server binds
loopback by default, every caller is anonymous, and callers see only
unrestricted sources (FR-VIS-10). The organization runs an OIDC provider.
The goal: agent clients act as named people, the existing group-visibility
rule keeps working driven by the token's groups, and a role model exists so
permissions can be added later without a rewrite. An `admin` role grants
operator visibility on MCP and access to the admin console.

### Decisions

1. **Each human signs in.** Agents carry the person's own provider token —
   not one service account per agent install. Roles attach to people and the
   audit keeps names.
2. **The caller carries roles and groups.** Roles exist so permissions can be
   used later; groups drive visibility now.
3. **`admin` maps to the operator flag** on both fronts: sees every source
   through MCP, and accesses the console.
4. **Both fronts specced; MCP built first.** The console's provider login
   shipped as the second phase on its own row (FR-AUTH-09).
5. **The service verifies provider tokens itself** (resource-server
   pattern). Approaches considered:
   - **A — verify provider tokens in the service (chosen).** The pattern
     ships with the MCP framework already in use; no new moving part; the
     person's identity survives end to end; every piece is generically named.
   - **B — a gateway in front verifies and passes headers.** Rejected: a new
     required moving part in every deployment, and the repository's rule is
     that nothing outside it is assumed of the deployer.
   - **C — the service issues its own tokens after a provider login.**
     Rejected: a second token issuer with a second lifecycle to run and
     test, and no gain over A.
6. **Local JWT verification** against the issuer's published keys (JWKS): no
   per-request round trip to the provider, no introspection endpoint.
7. **Auth is opt-in via configuration.** OIDC settings present → the endpoint
   demands valid tokens; a missing or invalid token is a hard refusal, never
   a silent downgrade to anonymous. Settings absent → today's behavior,
   unchanged. Auth is a config change, not a migration.
8. **The claim-to-caller mapping lives in the adapter;** the domain carries
   data and rules only. The role name `admin` is a fixed constant, not
   configurable — a configurable admin role name is one a provider's editor
   can rename into someone else.
9. **No new dependency for verification.** The MCP framework's own JWT
   verifier does the verification; the framework handles the refusal shape.
10. **Console gate:** only the `admin` role may use the console; every other
    authenticated person is refused. The console stays an operator tool
    (FR-VIS-12). The shared admin token is retired when SSO login goes live.
11. **Everything is generic OIDC; the deployed provider is never named in
    the repository** (NFR-CFG-05's guard). The deployment maps its provider
    into the generic variables; the guide shows the mapping with
    placeholders.

### Resolved during review

12. **Two auth tiers, one optional third variable.** Tier 1 — issuer plus
    audience — verifies tokens for every client, header-based or OAuth.
    Tier 2 — add the public URL — wraps the same verifier so OAuth-capable
    clients discover the authorization server via RFC 9728 protected-resource
    metadata. One branch in the composition root; the same resolver and claim
    mapping feed both. Consequence of staying generic: no dynamic client
    registration; OAuth clients register a public client with PKCE once, per
    the operator guide.
13. **Roles come from one claim: `roles`.** Merging the provider's
    realm-level and client-level role placements was rejected: those claim
    shapes are provider internals, and baking them in is exactly what the
    self-contained rule forbids. One convention instead — the deployment maps
    its roles into a `roles` claim; the service reads that claim verbatim. No
    claim → no roles → no `admin`, which the guide's verification step catches
    before anyone depends on it.
14. **Groups pass through, no normalization.** Normalizing in the service
    would paper over a convention mismatch — the same silent-failure class —
    and would break legitimate subgroup names. The operator guide makes the
    deployment align the provider's group mapper with the names
    `sources.yaml` uses. FR-AUTH-04: "exactly as the token emits them".

### As built (phase 1)

- The framework's auth provider is handed to the app builder by the
  composition root, built only when the settings are present.
- JWKS location is derived from the issuer's standard discovery document,
  fetched once at startup — a wrong issuer fails at startup with the
  variable named, not on the first request hours later.
- The verifier's unknown-`kid` refresh and refusal shape were confirmed
  against the installed framework version; FR-AUTH-02's caching is the
  verifier's built-in JWKS cache, not new code.
- The resolver reads the request's verified access token and maps claims;
  an unexpected mapping error keeps the fail-closed behavior (anonymous,
  logged, FR-VIS-11).
- The end-to-end run did not grow an authenticated leg: the refusal shape,
  header name, group-bound search and admin visibility are covered by
  in-process HTTP tests; a real-provider leg would add a moving part the
  unit suite does not need.

### As built (phase 2 — console login)

- The browser flow — authorize URL, PKCE S256, state check, token exchange,
  id_token verification — is authlib's, with its Starlette integration
  keeping the flow's state in a signed session cookie. The earlier
  "no new dependency" consideration lost to ~40 lines of hand-rolled
  security-critical plumbing it would have meant writing instead.
- One new signing secret keys the session cookie when SSO is live, in place
  of the token-derived key; the shared admin token is neither a valid bearer
  nor a valid cookie key any more.
- The switch is console-owned: client id, session secret and public URL turn
  SSO on together or not at all (a half-configuration refuses to start,
  naming what is missing); the issuer variable is reused — the same provider,
  and setting it alone still leaves the MCP front anonymous, because MCP auth
  also needs its audience.
- The token-paste form stays when SSO is off: the console is opt-in, so the
  form is the whole login until the variables are set; `/api/session`
  reports whether SSO is live so the page knows which door to show.
- The login and callback routes are mounted only when SSO is configured;
  both are top-level GET navigations, so the state cookie is `SameSite=lax`
  with a 10-minute life, while the session cookie keeps `SameSite=strict`.
  Logout reuses the session-delete route. Errors and the "not an admin"
  refusal are server-rendered pages — the operator is mid-redirect, not in
  the app.
- Tests stay offline: the three points where the flow library would touch
  the network are stubbed and the real redirect, state and cookie logic is
  driven; the crypto verification is the library's contract, not this
  suite's to re-prove.

### Live-verification follow-ups (fixed before the feature was called done)

A scripted OIDC provider drove the real flow in a real browser and found two
defects the offline stubbing could not see:

- **The audience was never checked.** The flow library verifies signature,
  expiry and nonce, and checks the issuer against the discovery document —
  but has no audience check at all. The console now demands issuer and
  audience explicitly, so a token issued for another client fails closed.
  FR-AUTH-09's row carries the explicit clause.
- **Verification failures surfaced as 500s.** The crypto library's errors
  are not the flow library's OAuth errors, so a bad signature or expired
  token fell into the generic handler: a 500 page for what is a refused
  sign-in. Failures are now converted to the flow's error class and land on
  the refusal page with a warning-level log naming the failure class.

## Visibility model

### Context

The catalog is shared; who sees what is decided per source, and the rule had
to work for anonymous callers before any authentication existed.

### Decisions

- **Coarse by design:** a source is unrestricted, or names the groups or
  roles allowed to see it. A caller either is in one of them or is not. No
  per-user or per-entry enforcement below source level.
- **Roles gate; groups are the fallback.** A source that names roles is
  visible only to a caller holding one of them, and its groups are then
  ignored for access; a source that names no roles falls back to the group
  rule (FR-VIS-13). Roles were added so permissions could be attached to
  people later; groups drive visibility now.
- **Fail closed everywhere:** no visibility row → invisible (FR-VIS-04); a
  resolver that raises → anonymous (FR-VIS-11); a hidden entry answers
  exactly like a nonexistent one (FR-VIS-08), so existence is not leaked.
- **The test runs in the query**, before ranking, limits and counts, so a
  restricted entry affects nothing a caller can observe (FR-VIS-07).
- **Visibility rows survive configuration changes safely:** recorded at the
  start of every run that touches a source and when a configuration change is
  applied (FR-VIS-03); a row outlives the source's removal from the
  configuration while it still has live entries (FR-VIS-05) — switching a
  source off never exposes it, and retiring it stays a separate, visible
  step.
- **Operator tools see everything** (FR-VIS-12): the CLI, the scheduler and
  the console are not subject to the rule; on the MCP front the `admin` role
  is the deliberate widening that grants operator status, granted by one
  provider role — and the reason a leaked admin token is as damaging as the
  shared token it replaces. The operator docs say so.