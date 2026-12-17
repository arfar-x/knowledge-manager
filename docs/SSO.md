# Single sign-on with Keycloak

How to put an OIDC provider in front of the catalog. Two doors use it:

- **The MCP server** (agents): it verifies the bearer token the agent sends, and
  the token's claims decide which sources the caller sees.
- **The admin console** (a browser): the operator signs in at the provider, and
  only a holder of the `admin` role gets in. The shared `ADMIN_TOKEN` is retired
  when this is live.

Both doors read the same two claims, `groups` and `roles`. This doc walks a
Keycloak setup. The general notes that fit any provider are in
[OPERATOR_GUIDE.md](OPERATOR_GUIDE.md) ("Requiring logins") and
[CONFIGURATION.md](CONFIGURATION.md).

Placeholders used below: realm `example`, issuer
`https://sso.example.com/realms/example`, audience `kb`, console at
`https://kb.example.com`. Replace them with yours.

Everything below can also be provisioned in one go with
[`scripts/keycloak_init.py`](../scripts/keycloak_init.py): idempotent, with a
`--dry-run` mode that prints every write and sends none.

## What each door reads

| Door | Login | Token verified | Claims read |
|---|---|---|---|
| MCP server | none -- it verifies the bearer token | access token | `aud` must equal `OIDC_AUDIENCE`; `groups`; `roles` |
| Admin console | authorization code + PKCE | id_token | `aud` must equal the console's client id; `roles` must contain `admin`; `groups` |

Three facts that shape every step below:

- **The role name `admin` is fixed in code.** It makes the holder an operator:
  sees every source, and is the only kind of user the console admits. Role names
  you invent (like `finance-reader`) gate the sources that name them.
- **The console reads the id_token; MCP reads the access token.** Turn on both
  "Add to ID token" and "Add to access token" on every mapper below, and neither
  door is left empty.
- **A claim that is not a list of strings fails closed.** The MCP caller becomes
  anonymous and the console refuses the sign-in; both log the reason. A claim
  that is simply missing is not an error -- it means no groups and no roles.

## What to create in Keycloak

### 1. Realm

Create (or use) a realm, `example` here. The issuer URL is
`https://<host>/realms/<realm>` with no trailing slash. Tokens carry it exactly,
and `OIDC_ISSUER` must match it exactly.

### 2. A client for the agents

This is the client the agents log in as; the MCP server itself never runs a
login -- it only verifies tokens.

- Name it, for example `kb-agent`.
- **Client authentication**: Confidential if the agents run somewhere that can
  hold a secret; Public otherwise.
- **Device Authorization Grant**: on, if any agent is a CLI that cannot run a
  browser flow. (On recent Keycloak versions the switch is under *Capability
  config*; on older ones under *Advanced*.)
- **Valid redirect URIs**: every tool that signs in through a browser needs
  its callback registered. The script's per-tool clients carry them already
  (see "Connect each agent tool" below); on one shared client, add them all.

The client alone does not make tokens acceptable: MCP checks the `aud` claim.
Step 5 adds it. For one client per agent tool -- and how each tool is pointed
at one -- see "How the agent tools register" below.

### 3. A client for the console

- Name it, for example `kb-console`.
- **Client authentication**: Off. The console is a public client -- it uses PKCE
  and holds no secret. Leave `ADMIN_OIDC_CLIENT_SECRET` empty.
- **Standard flow**: only. Leave Implicit flow, Direct access grants and Service
  accounts roles off.
- **Valid redirect URIs**: exactly `https://kb.example.com/auth/callback` --
  `ADMIN_PUBLIC_URL` + `/auth/callback`, with nothing added. The match is exact:
  scheme, host, path.

### 4. The operator role

Realm roles → *Create role*: name it `admin` (lowercase, exact). Assign it to
the people who operate the catalog. Guard it like the old shared token: an
`admin` token sees every source.

### 5. The audience for agent tokens

Client scopes → *Create client scope* (for example `kb-audience`), then add a
mapper of type **Audience** to it with *Included Custom Audience* = `kb` (the
value of `OIDC_AUDIENCE`). Assign the scope to the agent client (step 2).

Keep this mapper off the console client. The console checks the id_token's
`aud` against its own client id; a mapper that rewrites that audience locks
every operator out.

### 6. The two mappers -- the part that usually goes wrong

Keycloak's defaults do not match what `kb` reads. Add two mappers to a client
scope the agent client carries (or to the client's *Mappers* tab):

**Roles, as a top-level `roles` claim.** By default Keycloak nests realm roles
under `realm_access.roles`; `kb` reads a top-level `roles` claim and nothing
else.

- Add mapper → type *By Configuration* → **Realm Role**.
- *Token Claim Name*: `roles`.
- *Multivalued*: **on**. Without it Keycloak 23+ emits a single string
  instead of a list, and `kb` refuses a claim that is not a list.
- *Add to ID token*: on. *Add to access token*: on. (Keycloak's default puts
  roles in the access token only.)
- Leave the default `realm roles` mapper alone if other applications read
  `realm_access`; a second mapper is harmless.

**Groups, as a `groups` claim.**

- Add mapper → type *By Configuration* → **Group Membership**.
- *Token Claim Name*: `groups`.
- *Full group path*: **off**. Keycloak then emits plain group names
  (`engineering`), which is what `groups:` in `sources.yaml` carries. With the
  full path on, the claim holds `/engineering`, and it matches nothing.
- *Multivalued*: **on**, as above.
- *Add to ID token*: on. *Add to access token*: on.

Name rules, both claims: a name must not be empty, must be at most 128
characters, and must hold no comma and no control character. A name that breaks
a rule is dropped from the claim silently. Spaces and other punctuation are
fine.

### 7. Users

Create the users, put them in groups, and give the operators the realm role
`admin`. With *Full group path* off, a user in a nested group carries the
group's own name, not the path to it.

## How the agent tools register

No agent CLI carries a fixed client id. On first use each one either
registers itself -- Dynamic Client Registration (DCR), or a Client ID
Metadata Document where the realm offers one -- or signs in as a client id
you give it. Two ways through:

- **A client per tool (what the script builds).** The script creates one
  client per tool, with the claim mappers and the tool's callback already
  registered. Give each tool its config below. Keycloak's registration
  endpoint stays closed.
- **Self-registration.** Open the realm's registration endpoint (*Clients →
  Client registration*: issue an initial access token, or allow anonymous
  registration with a trusted-host policy). Each tool then creates its own
  client -- which does not carry the script's claim mappers. Add the two
  mappers from step 6 to the realm's default client scopes, or the tokens
  arrive without `roles` and `groups` and every caller is anonymous.

### Connect each agent tool

All six tools are public clients: PKCE, no secret. The client id is the
tool's name -- the one the script prints when it creates the client. Each
config pins the callback port so the callback matches the URI the script
registered. The MCP URL is yours; `https://kb.example.com/mcp` is the
placeholder used here. Checked against each tool's own docs, December 2026.

**Claude Code** -- add the server, then sign in with `/mcp` or
`claude mcp login kb`:

```bash
claude mcp add --transport http --client-id claude-code --callback-port 28010 \
    kb https://kb.example.com/mcp
```

Callback: `http://localhost:28010/callback`. Claude Code older than
v2.1.231 sends `127.0.0.1` instead of `localhost`. If you run that version,
run the script again with
`--redirect claude-code=http://127.0.0.1:28010/callback`.

**Codex** -- put this in `~/.codex/config.toml`, then run
`codex mcp login kb`:

```toml
[mcp_servers.kb]
url = "https://kb.example.com/mcp"

[mcp_servers.kb.oauth]
client_id = "codex"
callback_port = 28011
```

Callback: `http://127.0.0.1:28011/callback`. Codex inserts the listener
port into the callback at authorization time, so the registered URI must
carry it.

**Hermes Agent** -- put this in `config.yaml`, then run
`hermes mcp login kb`:

```yaml
mcp_servers:
  kb:
    url: "https://kb.example.com/mcp"
    auth: oauth
    oauth:
      client_id: "hermes-agent"
      redirect_port: 28012
```

Callback: `http://127.0.0.1:28012/callback`. `client_id` alone leaves
Hermes on a random port; `redirect_port` is what pins it. Hermes can also
run the device flow (`hermes mcp login kb --flow device`); the script
enables it on every agent client.

**Devin** -- give the client id where the plugin takes one:
`--oauth-client-id devin`, or `oauthClientId: devin` in its MCP config.
The callback runs on Devin's side: `https://api.devin.ai/mcp/oauth/callback`,
which the script registers. Devin's CIMD and DCR paths do not apply against
Keycloak, which offers neither.

**opencode** -- put this in `opencode.json`, then run
`opencode mcp auth kb`. On 1.x the entry sits directly under `mcp`, and the
keys are `clientId` and `clientSecret`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "kb": {
        "type": "remote",
        "url": "https://kb.example.com/mcp",
        "oauth": {
          "client_id": "opencode",
          "callback_port": 19876,
          "redirect_uri": "http://127.0.0.1:19876/callback"
        }
      }
    }
  }
}
```

Callback: `http://127.0.0.1:19876/callback`, pinned so it matches the
registered URI.

**Cursor** -- put this in `~/.cursor/mcp.json` (every project), or in
`.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "kb": {
      "url": "https://kb.example.com/mcp",
      "auth": { "CLIENT_ID": "cursor" }
    }
  }
}
```

`CLIENT_SECRET` and `scopes` are optional; a public client needs neither.
Cursor's callbacks are fixed, and the script registers both:
`http://localhost:8787/callback` (desktop) and
`https://cursor.com/agents/mcp/oauth/callback` (Cursor's web and agents).

If a tool moves its callback -- a version change, a port already taken --
give the client the new URI instead of widening it. `--redirect <client>=<uri>`
adds to what the script registered, and the script never removes anything.
The script uses exact URIs, not wildcards, on purpose: Keycloak's guidance
after CVE-2026-7504 is to list redirect URIs explicitly, and a port wildcard
(`http://localhost:*`) is a recent feature that older servers do not match.

## Configure `kb`

MCP front (`.env`, then restart `kb-mcp`):

```bash
OIDC_ISSUER=https://sso.example.com/realms/example
OIDC_AUDIENCE=kb
# Where agents reach this server. Without it the server does not advertise
# where to log in (RFC 9728), and every agent config above fails at
# discovery; only fixed-token callers work without it.
OIDC_PUBLIC_URL=https://kb.example.com
```

The server reads the provider's discovery document at startup: an issuer it
cannot reach fails startup, naming this variable. Setting only one of
`OIDC_ISSUER` / `OIDC_AUDIENCE` leaves the server **without authentication**
(it logs a warning) -- set both together.

Admin console (the three `ADMIN_` values turn SSO on together or not at all;
with SSO live, `ADMIN_TOKEN` opens nothing):

```bash
OIDC_ISSUER=https://sso.example.com/realms/example
ADMIN_OIDC_CLIENT_ID=kb-console
ADMIN_SESSION_SECRET=...                       # openssl rand -hex 24, 32+ characters
ADMIN_PUBLIC_URL=https://kb.example.com
# ADMIN_OIDC_CLIENT_SECRET: leave empty (public client).
# Behind a TLS proxy: ADMIN_COOKIE_SECURE=true
```

The console reads the discovery document at the first login, so a wrong issuer
surfaces as a failed sign-in, not as a console that will not start.

## Restrict sources to groups and roles

In `config/sources.yaml`, per source:

```yaml
groups: [engineering]        # only callers in one of these groups see it
roles: [finance-reader]      # roles gate first: a source naming roles ignores groups
```

- Neither set: unrestricted -- every caller sees it, anonymous included.
- `roles:` wins over `groups:` on the same source. A role name you use here
  needs a realm role of the same name (step 4 again, for `finance-reader`).
- The console does not edit visibility; change these lines in the file.

## Verify before you rely on it

1. **Claims exist and are arrays.** In Keycloak, evaluate a token for a real
   user (Clients → the client → *Client scopes* → *Evaluate*, or fetch one with
   `curl`): the id_token and the access token each carry top-level `roles` and
   `groups`, each a list of strings. Access tokens also carry `aud: kb`.
2. **A restricted source answers its group.** Fetch a token as a user in
   `engineering`, call `kb_search` with it: the engineering source appears, the
   finance one does not.
3. **The console admits the operator, refuses the rest.** Sign in as a user with
   the `admin` role -- you are in. Sign in as a plain user -- the provider sends
   you back, and the console answers "Not an admin".
4. **The token is retired.** With SSO live, the old `ADMIN_TOKEN` no longer
   opens the console.

Agents that send a fixed `Authorization: Bearer` header need a fresh token when
one expires: the provider's device flow, its account console, or a client with
a longer lifetime (see [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md)).

## When it does not work

| Symptom | Cause |
|---|---|
| `kb-mcp` will not start: "OIDC_ISSUER is not usable" | The issuer URL is wrong or unreachable. It must match the token's `iss` exactly, no trailing slash. |
| Half-configured warning, then every caller anonymous | Only one of `OIDC_ISSUER` / `OIDC_AUDIENCE` is set. |
| Every agent token refused | No `aud` claim: the audience mapper is missing, or `OIDC_AUDIENCE` differs from its value. |
| Console: "Sign-in failed" just after the provider redirects | Redirect URI mismatch: the provider must carry `ADMIN_PUBLIC_URL/auth/callback`, exactly. |
| Console: "Not an admin" | The user lacks the realm role `admin`, or the role mapper does not reach the id_token (claim name not `roles`, or "Add to ID token" off). |
| Console: "The provider's response could not be read" | A claim is not a list of strings -- check the mapper's claim name and shape. |
| A restricted source never appears for its group | The `groups` claim is missing (mapper off, or claim name not `groups`), or *Full group path* is on (`/engineering` ≠ `engineering`), or the name differs from `sources.yaml`. |
| Console refuses to start: "console SSO is half-configured" | One of `ADMIN_OIDC_CLIENT_ID`, `ADMIN_SESSION_SECRET`, `ADMIN_PUBLIC_URL` is missing. Set all three, or none. |