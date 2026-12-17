# Deployment runbook: an empty server to a verified stack

The procedure, end to end: provision the identity provider, configure `.env`,
start the stack, verify every door, connect the agent tools. This file is the
procedure. The references stay where they are:

- [`CONFIGURATION.md`](CONFIGURATION.md) — every variable, and which service sees it.
- [`SSO.md`](SSO.md) — the Keycloak side in detail: clients, mappers, per-tool configs.
- [`OPERATOR_GUIDE.md`](OPERATOR_GUIDE.md) — day two: sources, freshness, the console, backup.

Placeholders, replaced with yours before you run anything:

| Placeholder | What it is | Example shape |
|---|---|---|
| `sso.example.com` | the Keycloak server | `https://sso.example.com` |
| `example` | the Keycloak realm | a realm of its own, not `master` |
| `kb.example.com` | this server, as agents and browsers reach it | an internal host or IP |
| `kb-provisioner` | the account the init script signs in as | holds `realm-admin` in `example` |

Nothing here is machine-specific on purpose: the runbook names placeholders,
never real endpoints.

## 0. What you need before you start

- A Linux server with Docker and the compose plugin.
- This repository checked out on it. The init script runs from the checkout,
  through `uv` (Python 3.12+): `uv sync` once, then every command below is
  `uv run ...`.
- A Keycloak realm already created — the script provisions *inside* a realm,
  it does not create realms ([SSO.md §1](SSO.md)).
- A dedicated provisioning account, `kb-provisioner`, holding the realm's
  `realm-admin` role. Never hand master-realm credentials to a deployment
  script; a dedicated account can be audited and revoked on its own.
- Ports open to the staff network: `8322` (MCP) and the console port
  (default host mapping `8324`; any free port works, e.g.
  `ADMIN_PORT=8321`).

## 1. The environment file

```bash
cp .env.example .env
$EDITOR .env
```

The minimum without SSO: `POSTGRES_PASSWORD` and `READER_PASSWORD`. With SSO
— the setup this runbook assumes — three groups matter, and each is all-or-
nothing:

**The MCP front** ([SSO.md "Configure `kb`"](SSO.md)):

```bash
OIDC_ISSUER=https://sso.example.com/realms/example
OIDC_AUDIENCE=kb
OIDC_PUBLIC_URL=https://kb.example.com     # base URL, no /mcp path
```

`OIDC_ISSUER` must equal the provider's own issuer **exactly**, realm path
included. Check it, do not assume it:

```bash
curl -s https://sso.example.com/realms/example/.well-known/openid-configuration | grep '"issuer"'
```

A missing `/realms/example` is the most common mistake, and it fails at MCP
startup with the variable named in the log. `OIDC_PUBLIC_URL` is what the
server advertises as its login location (RFC 9728); without it, every agent
config fails at discovery.

**The console:**

```bash
ADMIN_DB_PASSWORD=...                              # its own database role
ADMIN_OIDC_CLIENT_ID=kb-console
ADMIN_SESSION_SECRET=$(openssl rand -hex 24)
ADMIN_PUBLIC_URL=https://kb.example.com:8321       # the exact URL you will type
```

`ADMIN_PUBLIC_URL` is compared against the browser's URL: same scheme, host
and port, nothing trailing — not a space, not a path. A trailing space is a
failed sign-in with no obvious cause.

**Reach:** `MCP_BIND=0.0.0.0` and `ADMIN_BIND=0.0.0.0` to serve the local
network; leave them at `127.0.0.1` when a reverse proxy or localhost-only
access is the plan. Plain `http` is acceptable inside a trusted network;
behind TLS, set `ADMIN_COOKIE_SECURE=true`.

## 2. Provision Keycloak

One command creates everything the stack needs: the `admin` realm role, the
default group, one client per agent tool with its exact callback registered,
the console client, the claim mappers, and the operator and member users.

Plan first — it reads the realm and prints every write, sending none:

```bash
uv run python scripts/keycloak_init.py \
  --keycloak-url https://sso.example.com \
  --realm example \
  --auth-realm example \
  --admin-user kb-provisioner \
  --console-url https://kb.example.com:8321 \
  --operator admin \
  --member engineering=engineering \
  --dry-run
```

Then the same command without `--dry-run`. It prompts for the
`kb-provisioner` password (hidden input), then for the new users' passwords.

What to know about the run:

- **Idempotent.** Every object is created when missing and *repaired* when it
  drifted; nothing is ever deleted, and an existing user's password is never
  touched. Re-run it after every `git pull` that touches the script — it is
  how a realm picks up mapper fixes (see the multivalued note below).
- **The mappers carry `multivalued: true`, and that flag is not optional.**
  Without it Keycloak 23+ emits a single role as a bare string instead of a
  list, and `kb` refuses a claim that is not a list
  ([keycloak/keycloak#29066](https://github.com/keycloak/keycloak/issues/29066)).
  The script sets it; a realm built by hand needs it too
  ([SSO.md §6](SSO.md)).
- **Profile completeness.** A fresh realm with strict profile validation
  refuses the password grant for a user missing first name, last name or
  email. The script sends all three at creation. Users made by hand in the
  console may be asked to "complete your profile" once at their first
  browser login — that prompt is Keycloak's, and answering it is enough.
- **Direct access grants stay Off.** The console and the agents use browser
  and device flows. Turn the toggle On on `kb-console` only to dump a token
  for debugging with the password grant — and turn it Off again after.

## 3. Start the stack

```bash
docker compose up -d --build                 # db, init, mcp, scheduler
docker compose --profile admin up -d         # + the console (opt-in)
docker compose ps
```

Expected: `kb-init` **Exited (0)** — it ran once, applied the schema, the
roles and the grants, and is done; the rest **Up (healthy)**. A warning about
swap limit capabilities is the kernel's, not the stack's; it is noise.

Two runtime notes earned the hard way:

- Some Docker runtimes (snap Docker on an old kernel, for one) fail **every**
  container exec with `EPERM` when `no-new-privileges` is set. The compose
  file does not set it on `kb-admin` for that reason. Do not add it back on
  such a host; on a mainstream runtime it is harmless either way.
- The console image is built from `frontend/` as well; a first build is
  slower. `docker compose --profile admin up -d --build kb-admin` after a
  front-end change.

## 4. Verify every door

1. **The auth wall.** An unauthenticated MCP request must be *refused with a
   pointer*, not a hang or a 500:

   ```bash
   curl -i http://kb.example.com:8322/mcp
   # 401, with a resource_metadata URL naming the provider
   ```

   No `OIDC_*` configuration means no wall — everyone is anonymous. That is
   the documented default, not a bug.
2. **The console.** Open `https://kb.example.com:8321` in a browser: it must
   redirect to Keycloak, and signing in as the operator user (`admin`) must
   land in the console UI. The member user (`engineering`) is refused there
   by design — the console is for the `admin` role only.
3. **A failing sign-in names itself.** The console log says which claim was
   malformed:

   ```bash
   docker compose --profile admin logs --tail 20 kb-admin
   # e.g. "the provider's claims could not be read: expected lists: groups=NoneType, roles=str"
   ```

   `roles=str` means a mapper lacks `multivalued` — re-run the init script.
4. **An agent tool.** Connect one per
   [SSO.md "Connect each agent tool"](SSO.md) and ask it to search. A working
   round trip proves the token, the audience, the mapper and the visibility
   rules in one move.

## 5. Who can reach what

- The MCP endpoint serves **machines that can reach its URL**. An internal
  deployment is reachable from staff machines on the internal network — and
  from nowhere else. Cloud-hosted agent flows (web agents, hosted IDE
  runners) execute their OAuth callback on vendor infrastructure and cannot
  complete a handshake against an internal URL; use the desktop clients of
  those tools, or publish the endpoint.
- The `admin` realm role is the only role that changes behaviour: it makes
  the caller an operator (full console, unrestricted view). Other roles and
  groups are pure visibility gates on sources.
- A source with neither `groups` nor `roles` is visible to everyone; with
  them, only to callers holding a match ([SSO.md "Restrict sources"](SSO.md)).

## 6. When it does not work

| Symptom | Cause | Fix |
|---|---|---|
| Console: "The provider's response could not be read" | A claim is not a list — usually a role mapper without `multivalued` | Re-run the init script; the log line names the claim |
| Console: "State not equal in request and response" | A stale callback tab, or a flow restarted mid-way | Close the tab, start from the console URL again |
| Agent fails at discovery / no login prompt | `OIDC_PUBLIC_URL` missing or wrong | Set it to the MCP front's base URL, restart `kb-mcp` |
| MCP fails at startup naming the issuer | `OIDC_ISSUER` wrong — typically missing `/realms/<realm>` | Match the provider's `issuer` field exactly (§1) |
| Login works, MCP answers 401 | Audience mismatch: `OIDC_AUDIENCE` ≠ the token's `aud` | `kb` expects `kb`; the script's `--audience` default is `kb` |
| Password grant refused for a user | Incomplete profile (VERIFY_PROFILE) | Complete the profile once in Keycloak, or let the script create users |
| Console refuses to start | `ADMIN_TOKEN` empty and the three SSO values not all set | Set all three `ADMIN_*` values, or one `ADMIN_TOKEN` |
| Container exec fails with EPERM | Runtime blocks `no-new-privileges` | See §3 — the flag is already off for `kb-admin` |

The fuller tables live in [SSO.md "When it does not
work"](SSO.md) and [OPERATOR_GUIDE.md "When something looks
wrong"](OPERATOR_GUIDE.md).

## 7. Upgrading later

```bash
git pull
docker compose up -d --build                 # new images; kb-init applies new migrations
uv run python scripts/keycloak_init.py <the same arguments as before>   # repairs realm drift
```

Migrations are append-only and `kb init` applies them on every start; the
provisioning script re-runs cleanly at any time (§2). Data lives in the
`kb_data` volume — back it up per
[OPERATOR_GUIDE.md "Backup and restore"](OPERATOR_GUIDE.md).