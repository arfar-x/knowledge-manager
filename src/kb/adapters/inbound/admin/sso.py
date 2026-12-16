"""The console's side of the provider login (FR-AUTH-09).

The browser flow -- the authorize URL, PKCE, the state check, the token
exchange and the id_token verification -- is authlib's, and its Starlette
client keeps the flow's state (the PKCE verifier, the nonce, the redirect
URI) in the signed cookie Starlette's SessionMiddleware writes. What lives
here is only the console's own rules: where the flow starts and ends, and
the redirect URI the provider must have registered.

Who the flow admits is not here either: the callback maps the verified
claims through `caller_from_claims` and gives the session cookie only to an
operator -- a caller holding the `admin` role.
"""

from __future__ import annotations

from typing import Any

from authlib.integrations.starlette_client import OAuth, OAuthError
from joserfc.errors import JoseError
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from kb.config import AdminSettings

DISCOVERY_PATH = "/.well-known/openid-configuration"
#: The route the callback lives on; the provider's registered redirect URI is
#: ADMIN_PUBLIC_URL + this (app.py mounts the route at the same path).
CALLBACK_PATH = "/auth/callback"
#: The one scope the flow needs: an id_token to verify and read roles from.
SCOPE = "openid"


def redirect_uri_for(settings: AdminSettings) -> str:
    """The console's callback URI, as the provider must have it registered."""
    return f"{settings.public_url}{CALLBACK_PATH}"


def build_sso(settings: AdminSettings) -> ConsoleSSO:
    """The console's client, registered against the provider it discovers.

    Nothing is fetched here: discovery happens on the first login, so a wrong
    issuer surfaces as a failed sign-in naming the provider's error, not as a
    console that will not start. PKCE is on (`code_challenge_method`), which
    is what lets the console stay a public client: no secret to hold.
    """
    oauth = OAuth()
    client = oauth.register(
        name="console",
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        server_metadata_url=f"{settings.oidc_issuer.rstrip('/')}{DISCOVERY_PATH}",
        client_kwargs={
            "scope": SCOPE,
            "redirect_uri": redirect_uri_for(settings),
            "code_challenge_method": "S256",
        },
    )
    return ConsoleSSO(
        client,
        redirect_uri_for(settings),
        issuer=settings.oidc_issuer or "",
        client_id=settings.oidc_client_id or "",
    )


class ConsoleSSO:
    """The two routes the console owns in the flow: start and finish."""

    def __init__(self, client: Any, redirect_uri: str, *, issuer: str, client_id: str) -> None:
        self._client = client
        self._redirect_uri = redirect_uri
        # authlib verifies the signature, the expiry and the nonce, and checks
        # the issuer from the discovery document -- but it never checks the
        # audience, and OIDC requires the relying party to. Passing both values
        # makes joserfc check them too: a token issued for another client, or
        # by another issuer, then fails closed like any other verification
        # failure. (authlib only defaults the issuer option when it is handed
        # no options at all, so both travel together.)
        self._claims_options = {
            "iss": {"values": [issuer]},
            "aud": {"value": client_id},
        }

    async def start(self, request: Request) -> RedirectResponse:
        """Send the browser to the provider; the flow's state rides the session cookie."""
        return await self._client.authorize_redirect(request, self._redirect_uri)

    async def finish(self, request: Request) -> dict:
        """The verified token, the provider's claims under `"userinfo"`.

        Raises authlib's `OAuthError` when the flow's state does not match
        what the session cookie holds, the exchange fails, or the id_token
        does not verify (signature, issuer, audience, nonce, expiry).
        """
        try:
            return await self._client.authorize_access_token(
                request, claims_options=self._claims_options
            )
        except JoseError as exc:
            # joserfc's verification errors are not authlib's OAuthError, so
            # without this the callback's generic handler would answer a bad
            # id_token with a 500. Reported by class, never by the token's
            # value -- the same rule the MCP front follows (FR-AUTH-07).
            raise OAuthError(
                error="id_token_verification_failed",
                description=f"{type(exc).__name__}: {exc}",
            ) from exc
