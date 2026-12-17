#!/usr/bin/env python3
"""Provision the Keycloak side of `kb`: clients, roles, groups, claim mappers,
and optionally users with passwords. Idempotent -- run it as often as you
like; it creates what is missing and repairs what drifted, and never deletes.

The shape it creates is the one docs/SSO.md describes:

- the realm role `admin` (the name kb's code fixes) and your groups;
- one client per agent tool (claude-code, codex, hermes-agent, opencode,
  devin, cursor -- override with --agent-client), each public with PKCE,
  the device flow on, and the exact redirect URI its config pins the
  callback port to (docs/SSO.md, "Connect each agent tool");
- the console client `kb-console`, redirect `<console-url>/auth/callback`;
- on every kb client, mappers that emit top-level `roles` and `groups` claims
  in both the id_token and the access token, and -- on the agent clients --
  an `aud` claim of `--audience`.

Endpoints and credentials come from flags or the environment (KC_URL,
KC_REALM, KC_AUTH_REALM, KC_ADMIN_USER, KC_ADMIN_PASSWORD, KC_TOKEN,
KC_AUDIENCE, KC_CONSOLE_URL, KC_USER_PASSWORD); nothing is hardcoded to a
deployment. The realm itself is not created here: make it in the admin
console first.

Plan first -- reads the realm, prints every write, sends none:

    python scripts/keycloak_init.py --keycloak-url https://sso.example.com \
        --realm example --dry-run

Then do it:

    KC_URL=https://sso.example.com KC_REALM=example \
    KC_ADMIN_USER=admin KC_ADMIN_PASSWORD=... \
    KC_CONSOLE_URL=https://kb.example.com \
    python scripts/keycloak_init.py --operator ops-user --member dev-one=engineering
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from dataclasses import dataclass
from urllib.parse import quote

import requests

#: The agent tools that get a client of their own; override with --agent-client.
#: None of these tools hardcodes a client id: each registers itself (DCR/CIMD)
#: or accepts a pre-registered id -- these clients are the pre-registration
#: path, and docs/SSO.md lists how each tool is pointed at one.
AGENT_CLIENTS = ("claude-code", "codex", "hermes-agent", "opencode", "devin", "cursor")
#: The redirect URI each agent client accepts: the exact callback the tool
#: sends when its config pins the callback port (docs/SSO.md, "Connect each
#: agent tool"). Exact URIs on purpose, no wildcards: after CVE-2026-7504
#: Keycloak's own guidance is to list redirect URIs explicitly, and a port
#: wildcard is a recent feature that older servers silently do not match.
AGENT_REDIRECTS = {
    "claude-code": ("http://localhost:28010/callback",),
    "codex": ("http://127.0.0.1:28011/callback",),
    "hermes-agent": ("http://127.0.0.1:28012/callback",),
    "opencode": ("http://127.0.0.1:19876/callback",),
    "devin": ("https://api.devin.ai/mcp/oauth/callback",),
    "cursor": ("http://localhost:8787/callback",
               "https://cursor.com/agents/mcp/oauth/callback"),
}
CONSOLE_CLIENT_ID = "kb-console"
#: Fixed in kb's code (src/kb/adapters/outbound/oidc.py): a configurable
#: admin role name is one a provider's editor can rename into someone else's.
ADMIN_ROLE = "admin"
DEFAULT_ROLES = (ADMIN_ROLE,)
DEFAULT_GROUPS = ("engineering",)

EPILOG = """\
examples:
  # Plan it: reads the realm, prints every write, sends none
  python scripts/keycloak_init.py --keycloak-url https://sso.example.com --realm example --dry-run

  # Do it: agent clients, console client, an operator and one member
  KC_URL=https://sso.example.com KC_REALM=example \\
  KC_ADMIN_USER=admin KC_ADMIN_PASSWORD=... KC_CONSOLE_URL=https://kb.example.com \\
  python scripts/keycloak_init.py --operator ops-user --member dev-one=engineering

The realm must already exist. After a successful run, set the OIDC_* values
in .env as docs/SSO.md describes, and verify a real token before trusting it.
"""


class KcError(RuntimeError):
    pass


class Kc:
    """The Keycloak Admin REST API: one session, one token, dry-run aware.

    Reads always go through; in dry-run a write prints nothing of its own
    (the caller already printed what it would do) and returns None, so every
    caller must cope with a missing result.
    """

    def __init__(self, base_url: str, *, dry_run: bool = False):
        self.base = base_url.rstrip("/")
        self.dry_run = dry_run
        self.session = requests.Session()
        self.token: str | None = None

    def login(self, auth_realm: str, username: str, password: str) -> None:
        r = self.session.post(
            f"{self.base}/realms/{auth_realm}/protocol/openid-connect/token",
            data={"grant_type": "password", "client_id": "admin-cli",
                  "username": username, "password": password},
            timeout=30,
        )
        if r.status_code != 200:
            raise KcError(
                f"login in realm '{auth_realm}' failed ({r.status_code}): {r.text[:200]}\n"
                "The admin user must exist in that realm and hold admin rights; "
                "the built-in admin-cli client must allow direct access grants."
            )
        self.token = r.json()["access_token"]

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get_json(self, path: str):
        """GET a path; None when it answers 404 -- the 'does not exist' answer."""
        r = self.session.get(f"{self.base}/admin{path}", headers=self._headers(), timeout=30)
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise KcError(f"GET {path} -> {r.status_code}: {r.text[:200]}")
        return r.json()

    def write(self, method: str, path: str, body=None, *, data=None):
        """Perform one write, or plan it in dry-run: returns the response."""
        if self.dry_run:
            return None
        r = self.session.request(method, f"{self.base}/admin{path}",
                                 headers=self._headers(), json=body, data=data, timeout=30)
        if r.status_code >= 400:
            raise KcError(f"{method} {path} -> {r.status_code}: {r.text[:200]}")
        return r


def act(kc: Kc, verb: str, what: str) -> None:
    """One line per step: what was done, or would be done."""
    if kc.dry_run:
        print(f"[dry-run] would {verb} {what}")
    else:
        print(f"[{verb}]{' ' * max(1, 8 - len(verb))} {what}")


def _id_from_location(response) -> str | None:
    """The internal id a 201's Location header carries ('.../users/<id>')."""
    if response is None:
        return None
    return response.headers.get("Location", "").rstrip("/").rsplit("/", 1)[-1] or None


# -- realm-level objects --------------------------------------------------


def ensure_role(kc: Kc, realm: str, name: str) -> None:
    if kc.get_json(f"/realms/{realm}/roles/{name}") is not None:
        act(kc, "ok", f"realm role '{name}' exists")
        return
    act(kc, "create", f"realm role '{name}'")
    kc.write("POST", f"/realms/{realm}/roles", {"name": name, "description": f"kb: {name}"})


def ensure_groups(kc: Kc, realm: str, names) -> dict[str, str]:
    """Name -> internal id. Groups are created once; membership is added later."""
    existing = kc.get_json(f"/realms/{realm}/groups?briefRepresentation=true") or []
    ids = {g["name"]: g["id"] for g in existing}
    for name in names:
        if name in ids:
            act(kc, "ok", f"group '{name}' exists")
            continue
        act(kc, "create", f"group '{name}'")
        r = kc.write("POST", f"/realms/{realm}/groups", {"name": name})
        ids[name] = _id_from_location(r) or f"<id of group '{name}'>"
    return ids


# -- clients and their claim mappers ---------------------------------------


@dataclass(frozen=True)
class ClientSpec:
    client_id: str
    name: str
    redirect_uris: tuple[str, ...] = ()
    device_flow: bool = False

    def representation(self) -> dict:
        rep = {
            "clientId": self.client_id,
            "name": self.name,
            "enabled": True,
            # Public: the console and the agent CLIs hold no secret (PKCE).
            "publicClient": True,
            "standardFlowEnabled": True,
            "implicitFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "redirectUris": list(self.redirect_uris),
            "attributes": {"pkce.code.challenge.method": "S256"},
        }
        if self.device_flow:
            # Keycloak keeps the device grant in client attributes; it
            # refuses a top-level field for it.
            rep["attributes"]["oauth2.device.authorization.grant.enabled"] = "true"
        return rep


def claim_mappers(audience: str | None) -> list[dict]:
    """The mappers that make a token readable by kb (docs/SSO.md).

    Both claim mappers reach the id_token and the access token: the console
    reads the id_token, the MCP front reads the access token.
    """
    mappers = [
        {
            "name": "kb-roles",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-usermodel-realm-role-mapper",
            # Top-level `roles`: Keycloak's default nests realm roles under
            # realm_access, and kb reads nothing but the top level.
            # `multivalued` is not optional: without it Keycloak 23+ emits a
            # single string (keycloak/keycloak#29066), and kb refuses a
            # claim that is not a list.
            "config": {"claim.name": "roles", "id.token.claim": "true",
                       "access.token.claim": "true", "multivalued": "true"},
        },
        {
            "name": "kb-groups",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-group-membership-mapper",
            # Full group path off: a claim of "/engineering" matches no
            # `groups:` entry in sources.yaml.
            "config": {"claim.name": "groups", "full.path": "false",
                       "id.token.claim": "true", "access.token.claim": "true",
                       "multivalued": "true"},
        },
    ]
    if audience:
        # Agent clients only: the console checks the id_token's aud against
        # its own client id, and an audience mapper there would lock every
        # operator out.
        mappers.append({
            "name": "kb-audience",
            "protocol": "openid-connect",
            "protocolMapper": "oidc-audience-mapper",
            "config": {"included.custom.audience": audience, "access.token.claim": "true",
                       "id.token.claim": "false", "userinfo.token.claim": "false"},
        })
    return mappers


def ensure_client(kc: Kc, realm: str, spec: ClientSpec) -> str | None:
    """Create or repair one client; returns its internal id, or None when it
    does not exist yet (a dry-run) -- callers then plan, not write."""
    found = kc.get_json(f"/realms/{realm}/clients?clientId={quote(spec.client_id)}") or []
    existing = next((c for c in found if c.get("clientId") == spec.client_id), None)
    want = spec.representation()
    if existing is None:
        act(kc, "create", f"client '{spec.client_id}'")
        r = kc.write("POST", f"/realms/{realm}/clients", want)
        return _id_from_location(r)

    # Repair drift; keep everything else the server or an operator added.
    merged = dict(existing)
    drifted = False
    for key, value in want.items():
        if key == "attributes":
            continue
        if key == "redirectUris":
            # Union, never replace: a URI registered by hand stays.
            value = sorted(set(existing.get(key) or []) | set(value))
        if merged.get(key) != value:
            merged[key] = value
            drifted = True
    attributes = dict(existing.get("attributes") or {})
    for key, value in want["attributes"].items():
        if attributes.get(key) != value:
            attributes[key] = value
            drifted = True
    merged["attributes"] = attributes
    if drifted:
        act(kc, "update", f"client '{spec.client_id}'")
        kc.write("PUT", f"/realms/{realm}/clients/{existing['id']}", merged)
    else:
        act(kc, "ok", f"client '{spec.client_id}' is as asked")
    return existing["id"]


def ensure_mappers(kc: Kc, realm: str, client_uuid: str, client_id: str,
                   mappers: list[dict]) -> None:
    existing = kc.get_json(f"/realms/{realm}/clients/{client_uuid}/protocol-mappers/models") or []
    by_name = {m.get("name"): m for m in existing}
    for want in mappers:
        current = by_name.get(want["name"])
        if current is None:
            act(kc, "create", f"claim mapper '{want['name']}' on '{client_id}'")
            kc.write("POST", f"/realms/{realm}/clients/{client_uuid}/protocol-mappers/models", want)
            continue
        config = current.get("config") or {}
        if all(config.get(k) == v for k, v in want["config"].items()):
            act(kc, "ok", f"claim mapper '{want['name']}' on '{client_id}' is as asked")
            continue
        act(kc, "update", f"claim mapper '{want['name']}' on '{client_id}'")
        kc.write("PUT", f"/realms/{realm}/clients/{client_uuid}/protocol-mappers/models/{current['id']}",
                 {**current, "config": {**config, **want["config"]}})


# -- users ------------------------------------------------------------------


def ensure_user(kc: Kc, realm: str, username: str, password: str | None, *,
                roles=(), group_ids: dict[str, str] | None = None) -> None:
    """Create a user when missing, set a password on the new one only, and
    make sure the roles and groups are assigned. An existing user's password
    is never touched."""
    found = kc.get_json(f"/realms/{realm}/users?username={quote(username)}&exact=true&briefRepresentation=true") or []
    user = next((u for u in found if u.get("username") == username), None)
    if user is None:
        act(kc, "create", f"user '{username}'")
        # A fresh realm resolves VERIFY_PROFILE at login and refuses the
        # password grant while the profile is incomplete -- the console's
        # "Required user actions" box stays empty while that happens. The
        # three profile fields below keep a created user able to sign in.
        r = kc.write("POST", f"/realms/{realm}/users",
                     {"username": username, "enabled": True,
                      "firstName": username.capitalize(),
                      "lastName": username.capitalize(),
                      "email": f"{username}@users.invalid"})
        user_id = _id_from_location(r)
        if password:
            act(kc, "create", f"password for '{username}'")
            kc.write("PUT", f"/realms/{realm}/users/{user_id}/reset-password",
                     {"type": "password", "value": password, "temporary": False})
        elif kc.dry_run:
            print("[dry-run] would set a password for "
                  f"'{username}' (from KC_USER_PASSWORD or a prompt, at run time)")
        else:
            print(f"[warn]    no password for '{username}': set KC_USER_PASSWORD, "
                  "or reset it in the admin console")
    else:
        user_id = user["id"]
        act(kc, "ok", f"user '{username}' exists -- password untouched")

    for role in roles:
        have = kc.get_json(f"/realms/{realm}/users/{user_id}/role-mappings/realm") or []
        if any(r.get("name") == role for r in have):
            continue
        rep = kc.get_json(f"/realms/{realm}/roles/{role}")
        if rep is None and not kc.dry_run:
            print(f"[warn]    realm role '{role}' does not exist; '{username}' not mapped to it")
            continue
        act(kc, "update", f"realm role '{role}' -> '{username}'")
        kc.write("POST", f"/realms/{realm}/users/{user_id}/role-mappings/realm",
                 [{"id": rep["id"] if rep else "<id>", "name": role}])

    for name, gid in sorted((group_ids or {}).items()):
        have = kc.get_json(f"/realms/{realm}/users/{user_id}/groups?briefRepresentation=true") or []
        if any(g.get("id") == gid for g in have):
            continue
        act(kc, "update", f"group '{name}' -> '{username}'")
        kc.write("PUT", f"/realms/{realm}/users/{user_id}/groups/{gid}")


# -- the whole run -----------------------------------------------------------


@dataclass(frozen=True)
class Config:
    realm: str
    roles: tuple[str, ...]
    groups: tuple[str, ...]
    clients: tuple[ClientSpec, ...]
    audience: str
    operators: tuple[str, ...] = ()
    members: tuple[tuple[str, tuple[str, ...]], ...] = ()


def provision(kc: Kc, cfg: Config, password: str | None = None) -> None:
    realm = cfg.realm
    if kc.get_json(f"/realms/{realm}") is None:
        raise KcError(
            f"realm '{realm}' does not exist -- create it in the admin console first; "
            "this script provisions a realm, it does not create one"
        )

    for name in cfg.roles:
        ensure_role(kc, realm, name)

    group_names = list(cfg.groups)
    for _, groups in cfg.members:
        group_names.extend(g for g in groups if g not in group_names)
    group_ids = ensure_groups(kc, realm, group_names)

    for spec in cfg.clients:
        client_uuid = ensure_client(kc, realm, spec)
        # The console client gets no audience mapper (see claim_mappers).
        mappers = claim_mappers(None if spec.client_id == CONSOLE_CLIENT_ID else cfg.audience)
        if client_uuid is None:
            if kc.dry_run:
                print(f"[dry-run] would add {len(mappers)} claim mappers to "
                      f"'{spec.client_id}' once it exists")
            continue
        ensure_mappers(kc, realm, client_uuid, spec.client_id, mappers)

    for username in cfg.operators:
        ensure_user(kc, realm, username, password, roles=(ADMIN_ROLE,))
    for username, groups in cfg.members:
        ensure_user(kc, realm, username, password,
                    group_ids={g: group_ids[g] for g in groups if g in group_ids})


# -- command line -------------------------------------------------------------


def parse_members(entries) -> tuple[tuple[str, tuple[str, ...]], ...]:
    out = []
    for entry in entries or []:
        name, sep, group_part = entry.partition("=")
        if not name.strip():
            raise ValueError(f"--member wants USERNAME[=GROUP[,GROUP...]], got {entry!r}")
        groups = tuple(g.strip() for g in group_part.split(",") if g.strip()) if sep else ()
        out.append((name.strip(), groups))
    return tuple(out)


def parse_redirects(entries) -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    for entry in entries or []:
        client, sep, uris = entry.partition("=")
        if not sep or not client.strip() or not uris.strip():
            raise ValueError(f"--redirect wants CLIENT=URI[,URI...], got {entry!r}")
        out.setdefault(client.strip(), []).extend(u.strip() for u in uris.split(",") if u.strip())
    return {client: tuple(uris) for client, uris in out.items()}


def build_clients(agents, redirects, console_url=None):
    """The clients one run provisions: the console, then one per agent tool.

    --redirect adds to a tool's default redirect URIs, never replaces them;
    a tool the script does not know gets none, so --redirect is how it joins.
    """
    clients = []
    if console_url:
        clients.append(ClientSpec(CONSOLE_CLIENT_ID, "kb admin console",
                                  redirect_uris=(f"{console_url}/auth/callback",)))
    for name in agents:
        uris = AGENT_REDIRECTS.get(name, ()) + redirects.get(name, ())
        clients.append(ClientSpec(name, f"kb agent: {name}",
                                  redirect_uris=tuple(dict.fromkeys(uris)),
                                  device_flow=True))
    return tuple(clients)


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="keycloak_init.py",
        description="Provision the Keycloak side of kb: clients, roles, groups, "
                    "claim mappers and users. Idempotent; see docs/SSO.md.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--keycloak-url", default=os.environ.get("KC_URL"),
                   help="Keycloak base URL, e.g. https://sso.example.com (env KC_URL)")
    p.add_argument("--realm", default=os.environ.get("KC_REALM"),
                   help="the realm to provision (env KC_REALM)")
    p.add_argument("--auth-realm", default=os.environ.get("KC_AUTH_REALM", "master"),
                   help="realm the admin user logs into (env KC_AUTH_REALM, default master)")
    p.add_argument("--admin-user", default=os.environ.get("KC_ADMIN_USER"),
                   help="admin username (env KC_ADMIN_USER)")
    p.add_argument("--admin-password", default=os.environ.get("KC_ADMIN_PASSWORD"),
                   help="admin password; prompted for when absent (env KC_ADMIN_PASSWORD)")
    p.add_argument("--token", default=os.environ.get("KC_TOKEN"),
                   help="use an existing admin token instead of logging in (env KC_TOKEN)")
    p.add_argument("--dry-run", action="store_true",
                   help="show every write, send none")
    p.add_argument("--audience", default=os.environ.get("KC_AUDIENCE", "kb"),
                   help="the aud claim agent tokens must carry (env KC_AUDIENCE, default kb)")
    p.add_argument("--console-url", default=os.environ.get("KC_CONSOLE_URL"),
                   help="the console's public URL; creates the kb-console client with "
                        "redirect <url>/auth/callback (env KC_CONSOLE_URL)")
    p.add_argument("--role", action="append",
                   help=f"realm role to ensure, repeatable (default: {', '.join(DEFAULT_ROLES)})")
    p.add_argument("--group", action="append",
                   help=f"group to ensure, repeatable (default: {', '.join(DEFAULT_GROUPS)})")
    p.add_argument("--agent-client", action="append",
                   help="agent client id, repeatable (overrides the built-in list)")
    p.add_argument("--redirect", action="append", metavar="CLIENT=URI[,URI...]",
                   help="redirect URIs to add to a client, repeatable")
    p.add_argument("--operator", action="append", metavar="USERNAME",
                   help="create (if missing) a user with the admin realm role and a password")
    p.add_argument("--member", action="append", metavar="USERNAME[=GROUP[,GROUP...]]",
                   help="create (if missing) a user with group memberships and a password")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    base = (args.keycloak_url or "").strip().rstrip("/")
    realm = (args.realm or "").strip()
    if not base or not realm:
        print("error: --keycloak-url (KC_URL) and --realm (KC_REALM) are required",
              file=sys.stderr)
        return 2

    kc = Kc(base, dry_run=args.dry_run)
    token = (args.token or "").strip()
    if token:
        kc.token = token
    else:
        admin_user = (args.admin_user or "").strip()
        if not admin_user:
            print("error: --admin-user (KC_ADMIN_USER) or --token (KC_TOKEN) is required",
                  file=sys.stderr)
            return 2
        password = args.admin_password or os.environ.get("KC_ADMIN_PASSWORD")
        if not password:
            if sys.stdin.isatty():
                password = getpass.getpass(f"Keycloak password for '{admin_user}': ")
            else:
                print("error: no terminal -- pass --admin-password or KC_ADMIN_PASSWORD",
                      file=sys.stderr)
                return 2
        try:
            kc.login(args.auth_realm, admin_user, password)
        except KcError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    try:
        redirects = parse_redirects(args.redirect)
        members = parse_members(args.member)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    agents = tuple(args.agent_client or ()) or AGENT_CLIENTS
    console_url = (args.console_url or "").strip().rstrip("/")
    if not console_url:
        print("[warn]    KC_CONSOLE_URL/--console-url not set: the console client is skipped")
    clients = list(build_clients(agents, redirects, console_url or None))

    cfg = Config(
        realm=realm,
        roles=tuple(args.role or ()) or DEFAULT_ROLES,
        groups=tuple(args.group or ()) or DEFAULT_GROUPS,
        clients=tuple(clients),
        audience=(args.audience or "kb").strip(),
        operators=tuple(args.operator or ()),
        members=members,
    )

    # A password for new users: the environment, or a hidden prompt. It is
    # never printed, and an existing user's password is never touched.
    user_password = (os.environ.get("KC_USER_PASSWORD") or "").strip() or None
    if (cfg.operators or cfg.members) and user_password is None and not kc.dry_run and sys.stdin.isatty():
        user_password = getpass.getpass("Password for new users: ")

    try:
        provision(kc, cfg, user_password)
    except KcError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print("dry run done -- nothing was sent." if kc.dry_run else "done.")
    print("Next: set the OIDC_* values in .env, connect each agent tool per "
          "docs/SSO.md, and verify a real token.")
    return 0


if __name__ == "__main__":
    sys.exit(main())