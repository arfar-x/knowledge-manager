"""The provisioning logic against a scripted Keycloak.

"Idempotent" means a second run writes nothing. The fake below records every
write and applies every create, so the suite proves that claim against real
state -- not just against a mock that always answers yes.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "keycloak_init.py"
_spec = importlib.util.spec_from_file_location("keycloak_init", SCRIPT)
kc_init = importlib.util.module_from_spec(_spec)
# The module's dataclasses resolve their annotations through sys.modules, so
# it must be registered there before it executes.
sys.modules["keycloak_init"] = kc_init
_spec.loader.exec_module(kc_init)


class FakeResponse:
    def __init__(self, location=None):
        self.headers = {"Location": location} if location else {}


class FakeKc:
    """Stands in for Kc: routes reads against a small world, applies writes."""

    def __init__(self, dry_run=False):
        self.dry_run = dry_run
        self.writes = []
        self.attempts = []       # every write call, dry-run included
        self.roles = {}          # name -> {"id", "name"}
        self.groups = {}         # name -> id
        self.clients = {}        # client_id -> representation (with id)
        self.mappers = {}        # (client_id, mapper name) -> representation
        self.users = {}          # username -> {"id", "username"}
        self.user_bodies = {}    # username -> the body it was created with
        self.user_roles = {}     # username -> {role names}
        self.user_groups = {}    # username -> {group names}
        self.passwords = set()   # usernames given a password in this run
        self._n = 0

    def _id(self):
        self._n += 1
        return f"id-{self._n}"

    # -- reads ------------------------------------------------------------

    def get_json(self, path):
        path_only, _, query = path.partition("?")
        rest = [p for p in path_only.split("/") if p][2:]  # drop realms/<realm>
        if rest == []:
            return {"realm": "example"}
        if len(rest) == 2 and rest[0] == "roles":
            return self.roles.get(rest[1])
        if rest == ["groups"]:
            return [{"id": gid, "name": name} for name, gid in self.groups.items()]
        if rest == ["clients"]:
            client = self.clients.get(self._query(query, "clientId"))
            return [client] if client else []
        if len(rest) == 4 and rest[0] == "clients" and rest[2:] == ["protocol-mappers", "models"]:
            client_id = self._client_id_of(rest[1])
            return [m for (cid, _), m in self.mappers.items() if cid == client_id]
        if rest == ["users"]:
            user = self.users.get(self._query(query, "username"))
            return [user] if user else []
        if len(rest) == 4 and rest[0] == "users" and rest[2:] == ["role-mappings", "realm"]:
            username = self._username_of(rest[1])
            return [{"id": self.roles[r]["id"], "name": r}
                    for r in sorted(self.user_roles.get(username, ()))]
        if len(rest) == 3 and rest[0] == "users" and rest[2] == "groups":
            username = self._username_of(rest[1])
            return [{"id": self.groups[g], "name": g}
                    for g in sorted(self.user_groups.get(username, ()))]
        raise AssertionError(f"unexpected read: {path}")

    @staticmethod
    def _query(query, key):
        for pair in query.split("&"):
            k, _, v = pair.partition("=")
            if k == key:
                return v
        return None

    def _client_id_of(self, uuid):
        return next((cid for cid, c in self.clients.items() if c["id"] == uuid), None)

    def _username_of(self, uid):
        return next((name for name, u in self.users.items() if u["id"] == uid), None)

    # -- writes -----------------------------------------------------------

    def write(self, method, path, body=None, *, data=None):
        self.attempts.append((method, path))
        if self.dry_run:
            return None
        self.writes.append((method, path, body))
        rest = [p for p in path.partition("?")[0].split("/") if p][2:]
        realm = path.split("/")[2]
        if rest == ["roles"] and method == "POST":
            self.roles[body["name"]] = {"id": self._id(), "name": body["name"]}
            return FakeResponse()
        if rest == ["groups"] and method == "POST":
            self.groups[body["name"]] = self._id()
            return FakeResponse(f"/admin/realms/{realm}/groups/{self.groups[body['name']]}")
        if rest[0] == "clients":
            if len(rest) >= 4 and rest[2:4] == ["protocol-mappers", "models"]:
                client_id = self._client_id_of(rest[1])
                key = (client_id, body["name"])
                if method == "POST":
                    self.mappers[key] = {"id": self._id(), **body}
                else:
                    self.mappers[key] = {**self.mappers.get(key, {}), **body}
                return FakeResponse()
            if method == "POST":
                client = {"id": self._id(), **body}
                self.clients[body["clientId"]] = client
                return FakeResponse(f"/admin/realms/{realm}/clients/{client['id']}")
            if method == "PUT" and len(rest) == 2:
                client_id = self._client_id_of(rest[1])
                self.clients[client_id] = {**self.clients[client_id], **body}
                return FakeResponse()
        if rest[0] == "users":
            if method == "POST" and len(rest) == 1:  # create the user
                self.users[body["username"]] = {"id": self._id(), "username": body["username"]}
                self.user_bodies[body["username"]] = body
                uid = self.users[body["username"]]["id"]
                return FakeResponse(f"/admin/realms/{realm}/users/{uid}")
            username = self._username_of(rest[1])
            if rest[2] == "reset-password":
                self.passwords.add(username)
                return FakeResponse()
            if rest[2] == "role-mappings":
                self.user_roles.setdefault(username, set()).add(body[0]["name"])
                return FakeResponse()
            if rest[2] == "groups":
                group = next(name for name, gid in self.groups.items() if gid == rest[3])
                self.user_groups.setdefault(username, set()).add(group)
                return FakeResponse()
        raise AssertionError(f"unexpected write: {method} {path}")


def config(**over):
    base = dict(
        realm="example",
        roles=("admin",),
        groups=("engineering",),
        clients=(
            kc_init.ClientSpec("kb-console", "console",
                               redirect_uris=("https://kb.example.com/auth/callback",)),
            kc_init.ClientSpec("claude-code", "agent", device_flow=True),
        ),
        audience="kb",
        operators=("ops-user",),
        members=(("dev-one", ("engineering",)),),
    )
    base.update(over)
    return kc_init.Config(**base)


def test_the_default_agent_clients_are_the_expected_tools():
    assert kc_init.AGENT_CLIENTS == (
        "claude-code", "codex", "hermes-agent", "opencode", "devin", "cursor")


def test_every_default_agent_client_has_an_exact_redirect():
    # CVE-2026-7504's lesson, baked in: explicit redirect URIs, no wildcards.
    assert set(kc_init.AGENT_REDIRECTS) == set(kc_init.AGENT_CLIENTS)
    for name, uris in kc_init.AGENT_REDIRECTS.items():
        assert uris, f"{name} has no redirect URI"
        for uri in uris:
            assert "*" not in uri, f"{name}: wildcard redirect {uri}"
            assert uri.startswith(("http://", "https://")), uri


def test_build_clients_wires_redirects_and_device_flow():
    by_name = {c.client_id: c for c in kc_init.build_clients(kc_init.AGENT_CLIENTS, {})}
    assert set(by_name) == set(kc_init.AGENT_CLIENTS)
    for name, spec in by_name.items():
        assert spec.redirect_uris == kc_init.AGENT_REDIRECTS[name]
        assert spec.device_flow
    # --redirect adds to the defaults, never replaces them.
    extra = kc_init.build_clients(("claude-code",),
                                  {"claude-code": ("http://localhost:29000/callback",)})
    assert extra[0].redirect_uris == ("http://localhost:28010/callback",
                                      "http://localhost:29000/callback")
    # A tool the script does not know gets nothing until --redirect says so.
    assert kc_init.build_clients(("mystery",), {})[0].redirect_uris == ()
    # The console client keeps its own exact redirect and no device flow.
    console = kc_init.build_clients((), {}, console_url="https://kb.example.com")[0]
    assert (console.client_id, console.redirect_uris, console.device_flow) == (
        "kb-console", ("https://kb.example.com/auth/callback",), False)


def test_dry_run_plans_everything_and_sends_nothing():
    world = FakeKc(dry_run=True)
    kc_init.provision(world, config(), password=None)
    # It planned the runs -- realm objects, clients and users included -- and
    # applied none of them. (Mappers and passwords for not-yet-created
    # objects are announced, not attempted: their ids do not exist yet.)
    assert len(world.attempts) >= 8
    assert any(p.endswith("/clients") for _, p in world.attempts)
    assert world.writes == []
    assert not (world.clients or world.users or world.roles or world.groups)


def test_first_run_creates_everything():
    world = FakeKc()
    kc_init.provision(world, config(), password="pw")
    assert {name: r["name"] for name, r in world.roles.items()} == {"admin": "admin"}
    assert set(world.groups) == {"engineering"}
    assert set(world.clients) == {"kb-console", "claude-code"}
    # The console carries the two claim mappers; an agent also carries the
    # audience mapper.
    console_mappers = {name for (cid, name) in world.mappers if cid == "kb-console"}
    agent_mappers = {name for (cid, name) in world.mappers if cid == "claude-code"}
    assert console_mappers == {"kb-roles", "kb-groups"}
    assert agent_mappers == {"kb-roles", "kb-groups", "kb-audience"}
    # Without `multivalued`, Keycloak 23+ emits one role as a bare string
    # instead of a list, and kb refuses a claim that is not a list
    # (keycloak/keycloak#29066).
    for cid in ("kb-console", "claude-code"):
        for name in ("kb-roles", "kb-groups"):
            assert world.mappers[(cid, name)]["config"]["multivalued"] == "true"
    # The operator holds admin; the member holds the group; both got a password.
    assert world.user_roles == {"ops-user": {"admin"}}
    assert world.user_groups == {"dev-one": {"engineering"}}
    assert world.passwords == {"ops-user", "dev-one"}


def test_created_users_carry_a_complete_profile():
    # A fresh realm resolves VERIFY_PROFILE at login and refuses the password
    # grant while the profile is incomplete; the fields must be present at
    # creation, or the user the script makes can never sign in.
    world = FakeKc()
    kc_init.provision(world, config(), password="pw")
    for username in ("ops-user", "dev-one"):
        body = world.user_bodies[username]
        assert body["firstName"] and body["lastName"], username
        assert body["email"].endswith("@users.invalid"), username


def test_a_second_run_writes_nothing():
    world = FakeKc()
    kc_init.provision(world, config(), password="pw")
    world.writes.clear()
    kc_init.provision(world, config(), password="pw")
    assert world.writes == []


def test_drift_is_repaired_and_only_drift():
    world = FakeKc()
    kc_init.provision(world, config(), password="pw")
    # Break two things: the agent audience, and the console's redirect URI.
    world.mappers[("claude-code", "kb-audience")]["config"]["included.custom.audience"] = "wrong"
    world.clients["kb-console"]["redirectUris"] = []
    world.writes.clear()
    kc_init.provision(world, config(), password="pw")
    kinds = sorted("mapper" if "/protocol-mappers/" in p else "client" for _, p, _ in world.writes)
    assert kinds == ["client", "mapper"], world.writes
    assert world.clients["kb-console"]["redirectUris"] == ["https://kb.example.com/auth/callback"]
    assert world.mappers[("claude-code", "kb-audience")]["config"]["included.custom.audience"] == "kb"


def test_a_missing_realm_is_refused_before_any_write():
    class NoRealm(FakeKc):
        def get_json(self, path):
            return None if path == "/realms/example" else super().get_json(path)

    with pytest.raises(kc_init.KcError, match="does not exist"):
        kc_init.provision(NoRealm(), config())