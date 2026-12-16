"""The console's provider login (FR-AUTH-09), exercised without a provider.

The flow itself -- the authorize URL, PKCE, the state check, the exchange, the
id_token verification -- is authlib's, and its contract is not this suite's to
re-prove. What is here is the console's own wiring: that the redirect carries
what the provider needs, that only a verified admin gets the session cookie,
that a callback outside the flow opens nothing, and that turning SSO on
retires the shared token while turning it off leaves the old door as it was.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from joserfc.errors import InvalidClaimError
from starlette.testclient import TestClient

from kb.adapters.inbound.admin import AdminServices, build_app
from kb.adapters.inbound.admin.auth import COOKIE, Auth
from kb.adapters.inbound.admin.sso import build_sso
from kb.config import AdminSettings, MissingSetting
from tests.application.fakes import (
    FakeClock,
    FakeEntryStore,
    FakeHeartbeats,
    FakeRunLog,
    FakeSyncQueue,
)

NOW = datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc)
TOKEN = "t" * 40
CSRF = {"X-KB-Admin": "1"}

ISSUER = "https://sso.example.com/realms/example"
AUTHORIZE_ENDPOINT = ISSUER + "/protocol/openid-connect/auth"
CALLBACK_URI = "https://kb.example.com/auth/callback"
#: What the provider's discovery document would carry. Only the endpoints the
#: flow reads matter here; the rest keep the document honest.
DISCOVERY = {
    "issuer": ISSUER,
    "authorization_endpoint": AUTHORIZE_ENDPOINT,
    "token_endpoint": ISSUER + "/protocol/openid-connect/token",
    "jwks_uri": ISSUER + "/protocol/openid-connect/certs",
    "response_types_supported": ["code"],
    "id_token_signing_alg_values_supported": ["RS256"],
}
ADMIN_CLAIMS = {
    "sub": "u1",
    "preferred_username": "operator",
    "roles": ["admin"],
    "groups": ["ops"],
}


def _sso_env() -> dict[str, str]:
    return {
        "OIDC_ISSUER": ISSUER,
        "ADMIN_OIDC_CLIENT_ID": "kb-console",
        "ADMIN_SESSION_SECRET": "s" * 40,
        "ADMIN_PUBLIC_URL": "https://kb.example.com",
    }


def _sso_settings() -> AdminSettings:
    return AdminSettings.from_env(_sso_env())


def _services(tmp_path, sso=None) -> AdminServices:
    return AdminServices(
        store=FakeEntryStore(),
        runs=FakeRunLog(),
        queue=FakeSyncQueue(),
        heartbeats=FakeHeartbeats(),
        clock=FakeClock(NOW),
        sources_file=tmp_path / "sources.yaml",
        sso=sso,
    )


def _stub_provider(
    monkeypatch, client, *, claims=None, exchanges=None, verify_error=None
) -> None:
    """Replace the three points where authlib would talk to the network:
    discovery, the token exchange, the id_token check."""

    async def discovery():
        return dict(DISCOVERY)

    async def exchange(**kwargs):
        if exchanges is not None:
            exchanges.append(kwargs)
        return {"access_token": "at", "id_token": "it", "token_type": "Bearer"}

    async def id_token(token, **kwargs):
        if verify_error is not None:
            raise verify_error
        return dict(claims if claims is not None else ADMIN_CLAIMS)

    monkeypatch.setattr(client, "load_server_metadata", discovery)
    monkeypatch.setattr(client, "fetch_access_token", exchange)
    monkeypatch.setattr(client, "parse_id_token", id_token)


def _sso_client(tmp_path, monkeypatch, **stub_kwargs) -> TestClient:
    settings = _sso_settings()
    sso = build_sso(settings)
    _stub_provider(monkeypatch, sso._client, **stub_kwargs)
    return TestClient(build_app(settings=settings, services=_services(tmp_path, sso)))


def _login(client: TestClient) -> str:
    """Start the flow; return the state the provider was sent."""
    resp = client.get("/auth/login", follow_redirects=False)
    assert resp.status_code == 302
    return parse_qs(urlparse(resp.headers["location"]).query)["state"][0]


# --- configuration ----------------------------------------------------------


def test_the_token_mode_is_unchanged_when_sso_is_not_configured(tmp_path):
    # Covers: FR-AUTH-09
    settings = AdminSettings.from_env({"ADMIN_TOKEN": TOKEN})
    assert not settings.sso_live
    client = TestClient(build_app(settings=settings, services=_services(tmp_path)))

    session = client.get("/api/session").json()
    assert session == {"authenticated": False, "sso_live": False}

    # The shared token still logs in, exactly as before.
    resp = client.post("/api/session", json={"token": TOKEN}, headers=CSRF)
    assert resp.status_code == 200
    assert COOKIE in client.cookies

    # And the SSO routes are not mounted: /auth/login is no redirect anywhere.
    assert client.get("/auth/login").status_code != 302


def test_sso_configuration_is_all_or_nothing():
    # Covers: FR-AUTH-09
    assert _sso_settings().sso_live

    # Half a configuration is refused, naming what is missing.
    with pytest.raises(ValueError) as excinfo:
        AdminSettings.from_env(
            {
                "OIDC_ISSUER": ISSUER,
                "ADMIN_OIDC_CLIENT_ID": "kb-console",
                "ADMIN_PUBLIC_URL": "https://kb.example.com",
            }
        )
    assert "ADMIN_SESSION_SECRET" in str(excinfo.value)

    # SSO without the shared issuer is refused too.
    with pytest.raises(ValueError) as excinfo:
        AdminSettings.from_env(
            {
                "ADMIN_OIDC_CLIENT_ID": "kb-console",
                "ADMIN_SESSION_SECRET": "s" * 40,
                "ADMIN_PUBLIC_URL": "https://kb.example.com",
            }
        )
    assert "OIDC_ISSUER" in str(excinfo.value)

    # Neither credential: the console still refuses to start unauthenticated.
    with pytest.raises(MissingSetting):
        AdminSettings.from_env({})


def test_the_session_secret_and_public_url_are_validated():
    # Covers: FR-AUTH-09
    full = {
        "OIDC_ISSUER": ISSUER,
        "ADMIN_OIDC_CLIENT_ID": "kb-console",
        "ADMIN_SESSION_SECRET": "s" * 40,
        "ADMIN_PUBLIC_URL": "https://kb.example.com",
    }
    with pytest.raises(ValueError):
        AdminSettings.from_env({**full, "ADMIN_SESSION_SECRET": "short"})
    with pytest.raises(ValueError):
        AdminSettings.from_env({**full, "ADMIN_PUBLIC_URL": "kb.example.com"})
    # A trailing slash is not part of the URL: the redirect URI is derived.
    assert (
        AdminSettings.from_env({**full, "ADMIN_PUBLIC_URL": "https://kb.example.com/"}).public_url
        == "https://kb.example.com"
    )


def test_when_sso_is_live_the_shared_token_opens_nothing():
    # Covers: FR-AUTH-09
    # The cookie's key is the session secret now: a cookie signed under the
    # old token is worthless, and the token itself matches nothing.
    auth = Auth("s" * 40, session_seconds=60, bearer_token=None)
    assert not auth.token_matches(TOKEN)
    assert not auth.cookie_valid(Auth(TOKEN, session_seconds=60).issue_cookie())
    assert auth.cookie_valid(auth.issue_cookie())


# --- the flow ---------------------------------------------------------------


def test_login_sends_the_browser_to_the_provider_with_pkce_state_and_nonce(
    tmp_path, monkeypatch
):
    # Covers: FR-AUTH-09
    client = _sso_client(tmp_path, monkeypatch)
    resp = client.get("/auth/login", follow_redirects=False)
    assert resp.status_code == 302

    location = urlparse(resp.headers["location"])
    assert (location.scheme, location.netloc, location.path) == (
        "https",
        "sso.example.com",
        "/realms/example/protocol/openid-connect/auth",
    )
    query = parse_qs(location.query)
    assert query["client_id"] == ["kb-console"]
    assert query["redirect_uri"] == [CALLBACK_URI]
    assert query["response_type"] == ["code"]
    assert query["scope"] == ["openid"]
    # PKCE S256, the CSRF state and the nonce are all present...
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] and query["state"] and query["nonce"]

    # ...and the flow's state rides in the signed session cookie, which is
    # lax (the provider's redirect back is a cross-site top-level GET) and
    # short-lived (flow state, not a credential).
    state_cookie = next(
        c for c in resp.headers.get_list("set-cookie") if c.startswith("kb_admin_sso_state=")
    )
    assert "samesite=lax" in state_cookie.lower()
    assert "max-age=600" in state_cookie.lower()


def test_the_callback_issues_a_session_cookie_for_an_admin(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    exchanges: list[dict] = []
    client = _sso_client(tmp_path, monkeypatch, exchanges=exchanges)
    state = _login(client)

    resp = client.get(f"/auth/callback?code=abc123&state={state}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/"
    session_cookie = next(
        c for c in resp.headers.get_list("set-cookie") if c.startswith(f"{COOKIE}=")
    )
    assert "samesite=strict" in session_cookie.lower()
    assert COOKIE in client.cookies

    # The exchange carried the code, the PKCE verifier and the registered
    # redirect URI -- proof the state stored at login came back.
    assert exchanges and exchanges[0]["code"] == "abc123"
    assert exchanges[0]["code_verifier"]
    assert exchanges[0]["redirect_uri"] == CALLBACK_URI

    # And the session opens the console.
    assert client.get("/api/session").json() == {"authenticated": True, "sso_live": True}


def test_a_callback_outside_the_flow_is_refused(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    client = _sso_client(tmp_path, monkeypatch)
    state = _login(client)

    wrong = client.get(f"/auth/callback?code=abc&state={state}x", follow_redirects=False)
    assert wrong.status_code == 400
    assert "Sign-in failed" in wrong.text
    assert COOKIE not in client.cookies

    missing = client.get("/auth/callback?code=abc", follow_redirects=False)
    assert missing.status_code == 400
    assert COOKIE not in client.cookies

    # The provider saying "no" is not a sign-in either.
    denied = client.get("/auth/callback?error=access_denied", follow_redirects=False)
    assert denied.status_code == 400
    assert COOKIE not in client.cookies


def test_the_flow_state_is_single_use(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    client = _sso_client(tmp_path, monkeypatch)
    state = _login(client)
    url = f"/auth/callback?code=abc123&state={state}"

    assert client.get(url, follow_redirects=False).status_code == 302
    # The state was consumed: replaying the callback opens nothing.
    assert client.get(url, follow_redirects=False).status_code == 400


def test_a_signed_in_user_without_the_admin_role_is_refused(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    client = _sso_client(tmp_path, monkeypatch, claims={"sub": "u2", "roles": ["viewer"]})
    state = _login(client)

    resp = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 403
    assert "Not an admin" in resp.text
    assert COOKIE not in client.cookies
    assert client.get("/api/session").json()["authenticated"] is False


def test_malformed_provider_claims_are_refused(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    # A claim of the wrong shape fails closed: no cookie, a readable page.
    client = _sso_client(tmp_path, monkeypatch, claims={"roles": "admin"})
    state = _login(client)

    resp = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 400
    assert COOKIE not in client.cookies


def test_an_id_token_that_fails_verification_is_a_clean_refusal(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    # The verification failures authlib's client lets through -- bad signature,
    # wrong claim, expired -- are joserfc errors, not authlib's OAuthError.
    # They must still land on the 400 page, not the 500 one: a token that does
    # not verify is a refused sign-in, not a console fault.
    client = _sso_client(tmp_path, monkeypatch, verify_error=InvalidClaimError("aud"))
    state = _login(client)

    resp = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 400
    assert "Sign-in failed" in resp.text
    assert COOKIE not in client.cookies


def test_the_callback_demands_the_issuer_and_its_own_audience(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    # authlib checks the signature, the expiry and the nonce but never the
    # audience; the console hands it both values so the check happens. A token
    # issued for another client, or by another issuer, must not open this one.
    settings = _sso_settings()
    sso = build_sso(settings)
    _stub_provider(monkeypatch, sso._client)
    seen: list[dict] = []

    async def id_token(token, **kwargs):
        seen.append(kwargs)
        return dict(ADMIN_CLAIMS)

    monkeypatch.setattr(sso._client, "parse_id_token", id_token)
    client = TestClient(build_app(settings=settings, services=_services(tmp_path, sso)))
    state = _login(client)

    resp = client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 302
    assert seen, "the id_token check ran"
    assert seen[0]["claims_options"] == {
        "iss": {"values": [ISSUER]},
        "aud": {"value": "kb-console"},
    }


# --- retirement -------------------------------------------------------------


def test_the_shared_token_is_retired_when_sso_is_live(tmp_path, monkeypatch):
    # Covers: FR-AUTH-09
    # The token may still be set in the environment; SSO wins outright.
    settings = AdminSettings.from_env({**_sso_env(), "ADMIN_TOKEN": TOKEN})
    assert settings.sso_live
    sso = build_sso(settings)
    _stub_provider(monkeypatch, sso._client)
    client = TestClient(build_app(settings=settings, services=_services(tmp_path, sso)))

    # Pasting the correct token is refused -- and told why.
    pasted = client.post("/api/session", json={"token": TOKEN}, headers=CSRF)
    assert pasted.status_code == 401
    assert pasted.json()["error"]["type"] == "sso_live"

    # The token as a bearer opens nothing.
    assert client.get("/api/config", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 401

    # A cookie signed under the old token is not the new key.
    stale = Auth(TOKEN, session_seconds=60).issue_cookie()
    assert (
        client.get("/api/config", headers={"Cookie": f"{COOKIE}={stale}"}).status_code == 401
    )
