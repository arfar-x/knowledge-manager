"""Caller authentication on the MCP front (spec §6.13, FR-AUTH).

Everything here is offline: the verifier is pointed at a generated key pair
instead of a live provider, and the HTTP-level tests drive the app in-process.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier, RSAKeyPair
from starlette.testclient import TestClient

from kb.adapters.inbound.mcp_server import build_app
from kb.adapters.outbound import oidc
from kb.adapters.outbound.oidc import build_auth, caller_from_claims, token_resolver
from kb.application.use_cases.get_entry import GetEntry
from kb.application.use_cases.search_catalog import SearchCatalog
from kb.config import Settings
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeClock, FakeEntryStore

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
ISSUER = "https://sso.example.com/realms/example"
AUDIENCE = "kb"
KEYS = RSAKeyPair.generate()

OPEN = Entry(
    id="open:1",
    type=EntryType.DOC,
    title={"en": "Payment reconciliation"},
    summary={"en": "How refund retries are handled."},
    keywords=("refund",),
    location=Location(kind="confluence", ref={"page_id": "1"}, url="https://wiki/1"),
    source_id="open",
    last_seen_at=NOW - timedelta(hours=1),
)
CLOSED = OPEN.model_copy(update={"id": "closed:1", "source_id": "closed"})


class StubContainer:
    def __init__(self, store: FakeEntryStore) -> None:
        clock = FakeClock(NOW)
        self.store = store
        self.search = SearchCatalog(store, clock)
        self.get_entry = GetEntry(store, clock)


def app_for(**options):
    store = FakeEntryStore()
    store.upsert(OPEN)
    store.upsert(CLOSED)
    store.apply_visibility(
        {"open": SourceAccess(), "closed": SourceAccess(groups=["eng"])}, at=NOW
    )
    return build_app(StubContainer(store), **options)


def seen(app):
    tool = asyncio.run(app.get_tool("kb_search"))
    out = asyncio.run(tool.run({"queries": ["refund"], "catalog_queries": ["refund"]})).structured_content
    return {hit["id"] for hit in out["hits"]}


def settings_for(**overrides) -> Settings:
    return Settings(database_url="postgresql://kb_reader:x@db/kb", **overrides)


def verifier_for(**overrides) -> JWTVerifier:
    options = {"public_key": KEYS.public_key, "issuer": ISSUER, "audience": AUDIENCE}
    options.update(overrides)
    return JWTVerifier(**options)


def token(**overrides) -> str:
    options = {"issuer": ISSUER, "audience": AUDIENCE}
    options.update(overrides)
    return KEYS.create_token(**options)


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "auth-test", "version": "0"},
    },
}


# --- FR-AUTH-01: opt-in, and only when fully configured ----------------------


def test_without_oidc_configuration_the_front_stays_anonymous():
    # Covers: FR-AUTH-01
    auth, resolve = build_auth(settings_for())
    assert auth is None
    assert resolve() == Caller.anonymous()


def test_a_half_configured_provider_warns_and_stays_anonymous(caplog):
    # Covers: FR-AUTH-01
    with caplog.at_level(logging.WARNING, logger="kb.auth"):
        auth, resolve = build_auth(settings_for(oidc_issuer=ISSUER))
    assert auth is None
    assert resolve() == Caller.anonymous()
    assert "half-configured" in caplog.text


def test_from_env_reads_the_oidc_variables():
    # Covers: FR-AUTH-01
    settings = Settings.from_env(
        {
            "DATABASE_URL": "postgresql://kb_reader:x@db/kb",
            "OIDC_ISSUER": ISSUER,
            "OIDC_AUDIENCE": AUDIENCE,
            "OIDC_PUBLIC_URL": "https://kb.example.com",
        }
    )
    assert (settings.oidc_issuer, settings.oidc_audience) == (ISSUER, AUDIENCE)
    assert settings.oidc_public_url == "https://kb.example.com"
    assert settings.oidc_configured


def test_build_auth_picks_the_provider_for_what_is_configured(monkeypatch):
    # Covers: FR-AUTH-01, FR-AUTH-08
    monkeypatch.setattr(oidc, "discover_jwks_uri", lambda issuer: f"{issuer}/jwks")

    auth, resolve = build_auth(settings_for(oidc_issuer=ISSUER, oidc_audience=AUDIENCE))
    assert isinstance(auth, JWTVerifier)
    assert auth.jwks_uri == f"{ISSUER}/jwks"
    assert resolve is token_resolver

    both, _ = build_auth(
        settings_for(
            oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_public_url="https://kb.example.com"
        )
    )
    assert isinstance(both, RemoteAuthProvider)
    assert isinstance(both.token_verifier, JWTVerifier)


# --- FR-AUTH-04/05/06: claims become a caller --------------------------------


def test_claims_become_a_caller():
    # Covers: FR-AUTH-04, FR-AUTH-05
    caller = caller_from_claims({"groups": ["web-team", "web-team"], "roles": ["engineering"]})
    assert caller.groups == frozenset({"web-team"}), "groups pass through, duplicates collapse"
    assert caller.roles == frozenset({"engineering"})
    assert not caller.operator

    admin = caller_from_claims({"roles": ["admin"], "groups": ["devops"]})
    assert admin.operator, "the admin role is today's operator flag (FR-VIS-12's rule)"

    assert caller_from_claims({}) == Caller.anonymous()
    assert caller_from_claims({"sub": "someone"}).groups == frozenset()


def test_invalid_names_are_filtered_and_wrong_shapes_fail_closed():
    # Covers: FR-AUTH-04, FR-AUTH-06
    caller = caller_from_claims({"groups": ["web-team", "a" * 129, "", "with,comma", 42]})
    assert caller.groups == frozenset({"web-team"}), "FR-VIS-02's shape applies to token names"

    for bad in ({"groups": "web-team"}, {"roles": {"admin": True}}, {"groups": 7}):
        with pytest.raises(ValueError):
            caller_from_claims(bad)


def test_a_mapping_failure_leaves_the_caller_anonymous(caplog):
    # Covers: FR-AUTH-06
    def broken() -> Caller:
        caller_from_claims({"groups": "web-team"})  # wrong shape: raises

    with caplog.at_level(logging.WARNING, logger="kb.mcp"):
        assert seen(app_for(resolve_caller=broken)) == {"open:1"}
    assert "anonymous" in caplog.text


# --- FR-AUTH-02/03: the verifier itself ---------------------------------------


def test_the_verifier_checks_signature_issuer_audience_and_expiry():
    # Covers: FR-AUTH-02, FR-AUTH-03
    verifier = verifier_for()
    valid = asyncio.run(verifier.verify_token(token(additional_claims={"groups": ["web-team"]})))
    assert valid is not None
    assert valid.claims["groups"] == ["web-team"]

    other = RSAKeyPair.generate()
    assert asyncio.run(verifier.verify_token(other.create_token(issuer=ISSUER, audience=AUDIENCE))) is None, "bad signature"
    assert asyncio.run(verifier.verify_token(token(issuer="https://other.example.com"))) is None
    assert asyncio.run(verifier.verify_token(token(audience="something-else"))) is None
    assert asyncio.run(verifier.verify_token(token(expires_in_seconds=-60))) is None, "expired"


# --- FR-AUTH-03/04/05/07/08: over HTTP ----------------------------------------


def test_http_refuses_missing_and_bad_tokens():
    # Covers: FR-AUTH-03
    app = app_for(auth=verifier_for())
    with TestClient(app.http_app(path="/mcp", transport="http")) as client:
        assert client.post("/mcp", json=INITIALIZE).status_code == 401
        assert (
            client.post("/mcp", json=INITIALIZE, headers={"Authorization": "Bearer not-a-token"}).status_code
            == 401
        )
        admitted = client.post(
            "/mcp", json=INITIALIZE, headers={"Authorization": f"Bearer {token()}"}
        )
        assert admitted.status_code != 401, "a valid token gets past the front door"


def test_no_response_or_log_carries_the_tokens_value(caplog):
    # Covers: FR-AUTH-07
    expired = token(expires_in_seconds=-60)
    app = app_for(auth=verifier_for())
    with caplog.at_level(logging.DEBUG):
        with TestClient(app.http_app(path="/mcp", transport="http")) as client:
            response = client.post(
                "/mcp", json=INITIALIZE, headers={"Authorization": f"Bearer {expired}"}
            )
    assert response.status_code == 401
    assert expired not in caplog.text
    assert expired not in response.text


def test_with_a_public_url_the_server_advertises_where_to_log_in():
    # Covers: FR-AUTH-08
    advertised = RemoteAuthProvider(
        token_verifier=verifier_for(),
        authorization_servers=[ISSUER],
        base_url="https://kb.example.com",
    )
    with TestClient(app_for(auth=advertised).http_app(path="/mcp", transport="http")) as client:
        metadata = client.get("/.well-known/oauth-protected-resource/mcp")
    assert metadata.status_code == 200
    assert metadata.json()["authorization_servers"] == [ISSUER]

    # Without a public URL there is no metadata to discover, but refusal
    # still works for clients that send a fixed token.
    bare = app_for(auth=verifier_for())
    with TestClient(bare.http_app(path="/mcp", transport="http")) as client:
        assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 404
        assert client.post("/mcp", json=INITIALIZE).status_code == 401


def test_over_http_a_valid_tokens_groups_bound_what_it_sees():
    # Covers: FR-AUTH-04, FR-AUTH-05
    app = app_for(auth=verifier_for(), resolve_caller=token_resolver)
    http_app = app.http_app(path="/mcp", transport="http")

    async def search(bearer: str) -> set[str]:
        def factory(headers=None, timeout=None, auth=None, **kwargs):
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=http_app),
                headers={"Authorization": f"Bearer {bearer}"} if bearer else {},
                timeout=timeout,
                **kwargs,
            )

        transport = StreamableHttpTransport("http://testserver/mcp", httpx_client_factory=factory)
        async with Client(transport) as client:
            result = await client.call_tool(
                "kb_search", {"queries": ["refund"], "catalog_queries": ["refund"]}
            )
        return {hit["id"] for hit in result.structured_content["hits"]}

    async def main():
        async with http_app.router.lifespan_context(http_app):
            return (
                await search(token(additional_claims={"groups": ["eng"]})),
                await search(token(additional_claims={"groups": ["sales"]})),
                await search(token(additional_claims={"roles": ["admin"]})),
            )

    member, outsider, admin = asyncio.run(main())
    assert member == {"open:1", "closed:1"}, "the token's groups bind the search as a resolver's would"
    assert outsider == {"open:1"}
    assert admin == {"open:1", "closed:1"}, "admin sees every source"
