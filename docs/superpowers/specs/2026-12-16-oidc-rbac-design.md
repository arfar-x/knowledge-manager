# OIDC RBAC for the MCP front — design

Date: 2026-12-16. Status: direction approved by the owner; reviewer round and
self-review folded in. Phase 1 (this change): MCP front. Phase 2 (next change,
specced here): console login. The FR-AUTH rows in `docs/SPEC.md` §6.13 and this
document ship in the same commit as the implementation they describe -- the
owner's rule: specs and plans are committed with their implementation, never
alone. Phase-1 rows are `done` there; FR-AUTH-09 (console) stays `planned`.

**A note on vocabulary.** The owner named a specific SSO product in conversation.
This repository's own guard — `tests/test_deployment.py`, NFR-CFG-05, backed by
AGENTS.md — fails the build on any file naming the stack of whatever deploys it,
and that product is on the list. Every file here therefore speaks generic OIDC:
`OIDC_ISSUER`, "the provider", placeholders only. The owner's provider works
exactly as designed — it is the issuer the configuration points at; the repo
never spells its name. Naming it inside the repo instead would mean amending
`_PARENT_NAMES` and the AGENTS.md rule: a constitutional decision for the owner,
not made here.

## Intent and why

The catalog answers "what knowledge exists and where it lives" over MCP. Agent
clients — Claude Code, opencode, hermes, codex — connect to that endpoint. Today
the front has no authentication: the server binds to loopback, every caller is
anonymous, and callers see only sources that name no group (spec §8.4, FR-VIS-10).
The spec puts caller authentication out of scope (§11) and FR-MCP-04 forbids the
server accepting credentials at all. Both lines change with this design.

The organization runs an OIDC provider. The goal: agents act as named people,
the existing group-visibility rule keeps working driven by the token's groups,
and a role model exists so permissions can be added later without a rewrite. An
`admin` role grants operator visibility on MCP and — in phase 2 — access to the
admin console.

## Decisions made (who decided what)

The owner decided:

1. **Each human signs in.** Agents carry the person's own provider token. Not one
   service account per agent install: roles attach to people and the audit keeps
   names.
2. **The caller carries roles and groups.** Roles: `engineering`, `sales`,
   `admin` (example set). Groups: `web-team`, `devops`, `dataops`, `crawl-team`,
   `ai-team`, etc. Roles exist so permissions can be used later; groups drive
   visibility now.
3. **`admin` maps to today's operator flag**, on both fronts: sees every source
   through MCP, and (phase 2) accesses the console.
4. **Spec both fronts, build MCP first.** The console's provider login gets FR
   rows marked `planned` in this change and lands as the next one.

My calls, stated for correction:

5. **Approach A** (below): KB verifies provider tokens itself. The owner was not
   asked to choose; B and C were rejected on the repo's own rules.
6. **Local JWT verification** against the issuer's published keys (JWKS), no
   per-request round trip to the provider, no introspection endpoint.
7. **Auth is opt-in via configuration.** OIDC settings present → the endpoint
   demands valid tokens; a missing or invalid token is a hard 401, never a silent
   downgrade to anonymous. Settings absent → today's behavior, unchanged.
8. **The claim-to-caller mapping lives in the adapter;** the domain carries data
   and rules only. The role name `admin` is a fixed constant, not configurable.
9. **No new dependency.** fastmcp 3.4.11's own `JWTVerifier` (joserfc-based,
   verified against the installed tree) does the verification.
10. **Phase 2 console gate:** only the `admin` role may use the console; every
    other authenticated person is refused. The console stays an operator tool
    (FR-VIS-12); the shared `ADMIN_TOKEN` is retired when SSO lands.
11. **Everything is generic OIDC; the provider is never named in the repo** (the
    guard note above). Whether the owner amends the guard to allow the name is
    theirs to decide; phase 1 does not depend on it.

Resolved in the review rounds (2026-12-16), all my calls — the owner can check
these while reading:

12. **Two auth tiers, one optional third variable.** Verified against the
    installed fastmcp: `JWTVerifier` (verification and 401s only) and
    `RemoteAuthProvider` (composes a verifier with RFC 9728 protected-resource
    metadata; takes `authorization_servers` and the server's public `base_url`).
    Tier 1 — `OIDC_ISSUER` + `OIDC_AUDIENCE` — verifies tokens for every client,
    header-based or OAuth. Tier 2 — add `OIDC_PUBLIC_URL` — wraps the same
    verifier in `RemoteAuthProvider` so OAuth-capable clients discover the
    authorization server. One branch in `container.py`; the same resolver and
    claim mapping feed both. Consequence of staying generic: no dynamic client
    registration (that rides with a provider-specific bundled fastmcp class the
    guard forbids importing by name); OAuth clients register a public client with
    PKCE once, per the operator guide.
13. **Roles come from one claim: `roles`.** The earlier draft merged the
    provider's realm-level and client-level role placements — those claim shapes
    are the provider's internals, and baking them in is exactly what the guard's
    spirit ("a standalone service knows nothing about what deploys it") forbids.
    One convention instead: the deployment maps its roles into a `roles` claim
    (operator guide shows the mapping and a verification step); KB reads that
    claim verbatim. No claim → no roles → no `admin`, which the guide's
    verification step catches before anyone depends on it.
14. **Groups pass through, no normalization.** A provider's group mapper may emit
    plain names or full paths depending on one setting; normalizing in KB would
    paper over a convention mismatch — the same silent failure class — and would
    break legitimate subgroup names. The operator guide makes the deployment
    align the mapper with the names `sources.yaml` uses. FR-AUTH-04 says
    "exactly as the token emits them".

## Goals

- G1. An agent client authenticates as a named person through the running
  provider, with no KB-side login page.
- G2. Group visibility keeps working exactly as specified (FR-VIS-01…12), driven
  by the token's groups claim.
- G3. Roles ride on the caller so a future permission check is additive; `admin`
  grants operator visibility now.
- G4. A deployment that sets no OIDC variables behaves exactly as today.
- G5. One coherent model across both fronts; the console part is specced, not
  built.

## Non-goals

- Per-action permission checks beyond `admin`. `engineering` and `sales` are
  carried and checked by nothing in phase 1.
- Write tools on MCP (still out of scope, §11).
- Per-user or per-entry enforcement below source level (C4 stands).
- Running, configuring or upgrading the provider. It is already running; the docs
  use placeholders only (`sso.example.com`).
- Dynamic client registration inside KB, token revocation, refresh-token
  handling. KB is a resource server, nothing more.

## Anti-goals

- KB becoming a token issuer or an identity store.
- A gateway or proxy as a required moving part.
- Silent anonymous fallback when auth is enabled and a token is bad — that hides
  misconfiguration behind "fewer results".
- Silent role or group mismatches: a convention the token does not follow is
  documented and verifiable, never quietly absorbed.
- Naming the deployed stack anywhere in the repo (the guard, NFR-CFG-05).

## Constraints

- **Spec-first.** This repo amends `docs/SPEC.md` before code: new rows enter as
  `planned`, tests claim them, the row flips to `done` in the same change.
  `tests/test_spec_coverage.py` enforces the dance.
- **The guard.** `tests/test_deployment.py` fails on any text file naming a
  parent project's stack; this design's vocabulary is part of that constraint.
- **Layering.** `domain/` and `application/` stay pure (no I/O imports;
  `tests/test_boundaries.py` walks the AST). Provider code is an adapter. Only
  `config.py` reads the environment; a new variable is five places (`config.py`,
  `.env.example`, `docs/CONFIGURATION.md`, `compose.yaml` for the roles that need
  it, a test).
- **The query path keeps its explicit env list.** The MCP service in
  `compose.yaml` gets the new variables by name, not via `env_file` — they are
  auth configuration, not source credentials, so the rule's intent holds.
- **No personal data in the repo.** Examples use placeholders; the personal-data
  grep runs before the commit like every commit.
- **Existing front doors.** FR-VIS-11 (resolver raises → anonymous, logged) keeps
  working for unexpected errors. The MCP tools keep returning structured errors
  instead of raising.

## Approaches

- **A — KB verifies provider tokens itself (chosen; my call).** The MCP front uses
  the resource-server pattern fastmcp 3.4 already ships (`JWTVerifier`,
  `RemoteAuthProvider`, `get_access_token()`, `require_scopes`): verify the
  bearer JWT's signature against the issuer's JWKS, check issuer/audience/expiry,
  map claims to a `Caller`. fastmcp handles the 401s, `WWW-Authenticate`, and —
  in tier 2 — the protected resource metadata OAuth-capable clients discover.
  Chosen because: the pattern ships with the framework already in use; it adds no
  moving part; the person's identity survives end to end; and every piece of it
  is generically named, so the guard stays green.
- **B — a gateway in front (oauth2-proxy & co) verifies and passes headers.**
  Rejected: a new required moving part in every deployment, and this repo's rule
  is that nothing outside it is assumed of the deployer. The provider is a
  dependency the owner named; a gateway would be one added without being asked.
- **C — KB issues its own tokens after a provider login.** Rejected: KB becomes a
  second token issuer with a second lifecycle to run and test, and no gain over A.

## The model

`Caller` (domain, amended) carries three things:

| field | source | checked by |
|---|---|---|
| `groups` | token `groups` claim, verbatim | visibility rule, unchanged (FR-VIS-06/07) |
| `roles` | token `roles` claim, verbatim | nothing in phase 1; the hook for permissions later |
| `operator` | role `admin` present at mapping time | `can_see` returns true always (existing rule) |

Group-name validation (`group_problem`) applies to roles the same way it applies
to groups — same shape, same limits. The mapping from claims to these fields
lives in the adapter; `domain/` keeps carrying and rule-keeping only.

Visibility semantics do not change: a source is unrestricted or names groups; a
caller sharing one sees it; the test runs in the query before ranking. An `admin`
caller is an operator and sees every source — a deliberate widening, granted by
one provider role, and the reason a leaked admin token is as damaging as the
shared token it replaces. The operator docs must say so.

## How it works — phase 1 (MCP front)

### Configuration

Three variables on `Settings` (the server process's class), five places each:

| variable | meaning | secret? |
|---|---|---|
| `OIDC_ISSUER` | issuer URL, e.g. `https://sso.example.com/realms/example`; **its presence with the audience enables auth (tier 1)** | no |
| `OIDC_AUDIENCE` | expected `aud` — the resource identifier registered in the provider | no |
| `OIDC_PUBLIC_URL` | the server's own public base URL; **optional** — with it, tier 2 advertises discovery metadata for OAuth clients (resolution 12) | no |

JWKS location is derived: `{OIDC_ISSUER}/.well-known/openid-configuration` then
`jwks_uri`, or the conventional `{issuer}/protocol/openid-connect/certs` — the
builder picks per what the installed verifier does and records it. `compose.yaml`:
the variables go on the MCP service's explicit env list.

### Verification

Tier 1: fastmcp's `JWTVerifier` with `jwks_uri` derived from the issuer,
`issuer` and `audience` from config; it caches keys and refreshes on an interval
(FR-AUTH-02's unknown-key rule is verified against the installed version at build
time). Tier 2: `RemoteAuthProvider(token_verifier=<the same JWTVerifier>,
authorization_servers=[issuer], base_url=public_url)` — signatures verified
against the installed 3.4.11. No hand-rolled JWT code either way; no new
dependency.

### Mapping and wiring

`build_app` gains an optional auth provider, built in `container.py` only when
the settings are present — the composition root stays the only place adapters are
constructed. The resolver becomes: read the current access token
(`fastmcp.server.dependencies.get_access_token()`, verified present in 3.4.11),
map `groups` → groups (verbatim), `roles` → roles (verbatim, `group_problem`
filter), `admin` → operator. An unexpected error in mapping keeps FR-VIS-11's
fail-closed behavior: anonymous, logged. Note for tests: `get_access_token()`
outside an HTTP request returns nothing, so unit tests build `Caller`s directly
and integration tests go through HTTP.

### Behavior matrix

| auth enabled | token | result |
|---|---|---|
| no | any / none | today's behavior: anonymous, sees unrestricted sources; loopback default stands |
| yes | valid | caller from claims; `admin` sees every source |
| yes | missing / invalid / expired | 401 + `WWW-Authenticate` (fastmcp middleware); no tool runs; nothing logged as anonymous |
| yes | valid but mapping raises | anonymous (FR-VIS-11), failure logged |

### Client stories

- **Header clients (all four, today):** a fixed `Authorization: Bearer <token>`
  in the MCP client config, from the provider's device flow or account console.
  Works in both tiers. Access tokens are short-lived by default; the guide shows
  how to get tokens that last (provider token settings, or a client with a longer
  lifespan).
- **OAuth-capable clients (Claude Code), tier 2 only:** the 401 carries the
  protected resource metadata fastmcp advertises; the client discovers the
  authorization server and runs the authorization-code flow with PKCE against a
  public client the operator registered once. Refresh is the client's own.

### Spec changes

Landed in `docs/SPEC.md` as new **§6.13 "Caller authentication and roles — `FR-AUTH`"**; the phase-1 rows ship `done` with the implementation, FR-AUTH-09 stays `planned`:

- FR-AUTH-01 — OIDC settings present ⇒ every request needs a valid bearer token;
  absent ⇒ FR-VIS-10 behavior unchanged.
- FR-AUTH-02 — local verification: signature via cached JWKS (unknown key id and
  interval refresh), issuer equality, audience membership, expiry; no
  per-request network call except a cache miss.
- FR-AUTH-03 — missing/invalid/expired token refused with an authentication
  error; no tool runs; not treated as anonymous.
- FR-AUTH-04 — the token's groups become the caller's groups exactly as emitted,
  without normalization; FR-VIS-06/07 apply unchanged; no groups claim ⇒ no
  groups.
- FR-AUTH-05 — the caller's roles are the token's `roles` claim, exactly as
  emitted; the guide documents the provider-side mapping; `admin` makes the
  caller an operator under FR-VIS-12's rule (FR-VIS-12 itself stays untouched —
  the reference carries the amendment).
- FR-AUTH-06 — a mapping failure fails closed to anonymous and is logged
  (FR-VIS-11 applies).
- FR-AUTH-07 — no response, log line or error message carries a token's value;
  failures are reported by class (expired, bad signature, wrong issuer or
  audience).
- FR-AUTH-08 — with a public URL configured, the server advertises RFC 9728
  resource metadata; without it, verification and refusal still work for fixed
  -token clients.
- FR-AUTH-09 (phase 2) — the console logs in through the provider; only the
  `admin` role reaches it; the shared admin token stops working when SSO login is
  live.

Landed with the implementation (they amend `done` rows whose tests exist, so
they rode with the code that changes their meaning):

- **FR-MCP-04** amended: the bearer token FR-AUTH verifies is the one credential
  the server accepts; per-user query variables stay forbidden. Its test
  (`test_the_server_asks_for_no_credentials`) still holds: the default build has
  `auth is None`, and no credential-shaped tool argument exists.
- **§8.4** prose: "carries no authentication" is now tier-dependent.
- **§11**: caller authentication moves from out of scope into scope — MCP phase
  1 shipped, console phase 2 still specced; per-action permissions below `admin`
  stay out until they carry their own rows.

### Tests

- **Unit:** claims → `Caller` mapping (admin → operator, groups verbatim, roles
  verbatim with the existing name filter, no claims ⇒ empty sets); verifier
  against a forged JWKS (bad signature, wrong `iss`/`aud`, expired) — all
  offline, fake keys.
- **Integration:** auth enabled → 401 without a token; a valid token's groups
  bound search exactly as today; an admin token sees a restricted source; auth
  disabled → today's anonymous behavior.
- **Boundaries/config/deployment:** the new variables pass the five-places test;
  `test_boundaries.py` and `test_deployment.py` unchanged and passing — the
  vocabulary rule is part of the acceptance, not an afterthought.
- **e2e:** whether `e2e/run.py` grows an authenticated leg is the builder's
  call; the 401 shape and header name are worth one leg if cheap.

### Docs

- `docs/OPERATOR_GUIDE.md`: provider setup with placeholders — a client for the
  catalog resource; **an audience mapper so tokens carry `aud`** (many providers
  emit none by default; without it every token is refused — loudly, but
  confusingly); `OIDC_ISSUER` must match the issuer URL exactly; roles mapped
  into a `roles` claim (resolution 13) with a verification step: sign in as an
  `admin` user and confirm a restricted source becomes visible; the provider's
  group claim aligned with the names `sources.yaml` uses — plain names or full
  paths, one convention, checked the same way (resolution 14); token-lifetime
  guidance for header clients; the tier-2 note (public client + PKCE, no dynamic
  registration); and the warning that an admin token sees every restricted
  source. None of it names the deployed product.
- `docs/CONFIGURATION.md`: the three variables and which service sees them.
- `.env.example`: all three, commented, with what breaks if wrong (auth never
  turns on; a wrong audience refuses every token; a missing public URL only
  costs discovery).

## How it works — phase 2 (console, specced only)

The console (Starlette + React) moves from the shared `ADMIN_TOKEN` cookie to a
provider login: authorization-code flow with PKCE against the running provider,
the session cookie issued from the verified result, only the `admin` role
admitted, everyone else refused with a clear page. The frontend's login screen
becomes a "Sign in with SSO" button; the token-paste form disappears. FR-AUTH-09
carries the row as `planned`. The database role and the "console never writes the
catalog" rule (a `sync_request` row, carried by the scheduler) are untouched —
this changes who logs in, not what the console may do.

## What the builder decided (phase 1, as built)

- **fastmcp wiring.** `FastMCP(auth=...)` takes the provider directly: a bare
  `JWTVerifier` (tier 1) or a `RemoteAuthProvider` wrapping it (tier 2), built
  in `container.build_mcp_auth` and handed to `build_app`. The verifier's
  unknown-`kid` refresh and 401 shape were confirmed against 3.4.11; FR-AUTH-02's
  caching is the verifier's built-in JWKS cache, not new code.
- **JWKS discovery** uses the standard `.well-known/openid-configuration`
  document (`discover_jwks_uri`), fetched once at startup where a wrong issuer
  fails with the variable named. No provider-specific path is assumed.
- **File placement.** `adapters/outbound/oidc.py` holds the verifier wiring, the
  claims→`Caller` mapping and the resolver; `Caller` grows a `roles` field
  (default empty, so every existing caller is unchanged).
- **FR wording** is in the spec's own style; the eight phase-1 rows are `done`.
- **The e2e run did not grow an authenticated leg.** The 401 shape, the header
  name, group-bound search and admin visibility are all covered by in-process
  HTTP tests in `tests/adapters/test_mcp_auth.py`; a real-provider leg would add
  a moving part the unit suite does not need. Left as a possible later addition.

## What the builder decided (phase 2, as built)

- **authlib runs the flow.** `StarletteOAuth2App` (declared in the `admin`
  extra; it arrives transitively via fastmcp either way) builds the authorize
  URL, PKCE S256, the state check, the exchange and the id_token verification;
  its Starlette integration keeps the flow's state in a signed session cookie
  (`SessionMiddleware`, mode 1 -- no cache adapter, nothing new to run). The
  earlier "no new dependency" consideration lost to ~40 lines of hand-rolled
  security-critical plumbing it would have meant writing instead.
  `itsdangerous` joins the extra because SessionMiddleware imports it.
- **One new signing secret.** `ADMIN_SESSION_SECRET` keys the final
  `kb_admin_session` cookie when SSO is live, in place of the token-derived
  key; `Auth` grew a `bearer_token` argument that is `None` when SSO is live,
  so the retired token matches nothing. Decision #10 holds outright: the token
  is neither a valid bearer nor a valid cookie key any more.
- **The switch is console-owned.** `ADMIN_OIDC_CLIENT_ID`,
  `ADMIN_SESSION_SECRET` and `ADMIN_PUBLIC_URL` turn SSO on together or not at
  all (a half-configuration refuses to start, naming what is missing);
  `OIDC_ISSUER` is reused -- the same provider, and setting it alone still
  leaves the MCP front anonymous, because MCP auth also needs its audience.
- **The token-paste form stays when SSO is off.** The phase-2 sketch had the
  form disappear; as built the console is opt-in, so the form is the whole
  login until the three variables are set, and a single "Sign in with SSO"
  link replaces it after. `/api/session` reports `sso_live` so the page knows
  which door to show.
- **Routes and cookies.** `GET /auth/login` and `GET /auth/callback` are mounted
  only when SSO is configured; both are top-level GET navigations, so the
  state-cookie is `SameSite=lax` (the provider's redirect back is cross-site)
  with a 10-minute life, while the session cookie keeps `SameSite=strict`.
  Logout reuses `DELETE /api/session`. Errors and the "not an admin" refusal
  are server-rendered pages -- the operator is mid-redirect, not in the app.
- **Tests stay offline.** `tests/adapters/test_admin_sso.py` stubs the three
  points where authlib would touch the network (discovery, the exchange, the
  id_token check) and drives the real redirect, state and cookie logic; the
  crypto verification is authlib's contract, not this suite's to re-prove.

### Live-verification follow-up (found the same evening, fixed with the flow)

A scripted OIDC provider drove the real flow in a real browser (discovery over
HTTP, PKCE exchange, JWKS signature checks). It found two defects the offline
stubbing could not see, both fixed before the feature was called done:

- **The audience was never checked.** authlib's `parse_id_token` verifies the
  signature, the expiry and the nonce, and checks the issuer against the
  discovery document -- but it has no audience check at all. The console now
  passes `claims_options` (`iss` + `aud`) through `authorize_access_token`, so
  joserfc enforces both; a token issued for another client fails closed like
  any other verification failure. FR-AUTH-09's row grew the explicit clause
  ("signature, issuer, audience, nonce and expiry"); two tests cover the
  wiring (`test_the_callback_demands_the_issuer_and_its_own_audience`) and the
  clean refusal.
- **Verification failures surfaced as 500s.** joserfc's errors are not
  authlib's `OAuthError`, so a bad signature, an expired token or a missing
  nonce fell into the callback's generic handler: a 500 page and an ERROR
  traceback for what is a refused sign-in. `ConsoleSSO.finish` now converts
  `JoseError` to `OAuthError`, which lands on the 400 page with a warning-level
  log naming the failure class. `joserfc` is declared in the `admin` extra and
  the dev group, because `sso.py` imports it.

The harness itself stays outside the repository; the "no authenticated e2e
leg" decision above stands -- the offline suite is the committed gate, and the
live run is how these two were caught.

## Rollout

Auth is off by default: existing deployments are unaffected until the variables
are set. Tier 1 is two variables; tier 2 adds the public URL. Turning it on is a
config change plus provider client setup — no data migration, no reindex. Phase 2
(console login) has landed too, on its own row, FR-AUTH-09.
