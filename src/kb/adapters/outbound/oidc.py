"""Caller authentication against an OIDC provider (spec §6.13, FR-AUTH).

The MCP front is a resource server: it verifies the bearer token a client sent
against the provider's published keys and maps the verified claims to a
`Caller`. It never issues tokens, never runs a login page, and knows the
provider only through its issuer URL. With nothing configured, `build_auth`
hands back no provider and every caller stays anonymous, exactly as FR-VIS-10
describes -- auth is opt-in, and turning it on is a config change, not a
migration.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

import requests
from fastmcp.server.auth import AuthProvider, RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.dependencies import get_access_token

from kb.config import Settings
from kb.domain.visibility import Caller, group_problem

logger = logging.getLogger("kb.auth")

#: The one role that changes behaviour: it makes the caller an operator under
#: FR-VIS-12's rule (FR-AUTH-05). Fixed on purpose -- a configurable admin
#: role name is one a provider's editor can rename into someone else.
ADMIN_ROLE = "admin"

_DISCOVERY_PATH = "/.well-known/openid-configuration"


def caller_from_claims(claims: Mapping[str, Any]) -> Caller:
    """The caller a verified token's claims describe (FR-AUTH-04/05).

    Groups and roles pass through exactly as the provider emitted them, minus
    names the visibility rule could never match anyway (FR-VIS-02's shape). A
    claim present with the wrong shape raises instead: the resolver then fails
    closed to anonymous and the failure is logged (FR-AUTH-06), rather than a
    convention mismatch being absorbed in silence.
    """
    try:
        groups = _names(claims.get("groups"))
        roles = _names(claims.get("roles"))
    except ValueError:
        # A convention mismatch is the failure (FR-AUTH-06 wants it logged);
        # a generic line cannot be debugged from, so name both claims' shapes.
        raise ValueError(
            f"expected lists: groups={type(claims.get('groups')).__name__}, "
            f"roles={type(claims.get('roles')).__name__}") from None
    return Caller(groups=frozenset(groups), roles=frozenset(roles), operator=ADMIN_ROLE in roles)


def _names(claim: object) -> list[str]:
    if claim is None:
        return []
    if not isinstance(claim, list):
        raise ValueError(f"expected a list of names, got {type(claim).__name__}")
    return [name for name in claim if isinstance(name, str) and group_problem(name) is None]


def discover_jwks_uri(issuer: str) -> str:
    """The provider's key-set URL, from its standard discovery document.

    Called once at startup: a provider that cannot answer here is a
    misconfiguration, and this repo's rule is that configuration fails at
    startup with the variable named -- not on the first request, hours later.
    """
    url = issuer.rstrip("/") + _DISCOVERY_PATH
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        jwks_uri = response.json().get("jwks_uri")
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"OIDC_ISSUER is not usable: could not read {url} ({exc})") from exc
    if not jwks_uri:
        raise RuntimeError(f"{url} carries no jwks_uri -- check OIDC_ISSUER")
    return jwks_uri


def token_resolver() -> Caller:
    """The caller behind the request's verified token (FR-AUTH-01..06).

    The auth middleware has admitted the request before any tool runs, so the
    token is always present; a missing one means no middleware is in front,
    and anonymous is the only safe answer.
    """
    access_token = get_access_token()
    if access_token is None:
        return Caller.anonymous()
    return caller_from_claims(access_token.claims)


def build_auth(settings: Settings) -> tuple[AuthProvider | None, Callable[[], Caller]]:
    """The MCP front's `(auth provider, caller resolver)`, or `(None, anonymous)`.

    The provider verifies tokens locally against the provider's JWKS, cached
    and refreshed by the verifier (FR-AUTH-02). With a public URL configured
    it also advertises protected-resource metadata, so OAuth-capable clients
    can discover the provider on their own (FR-AUTH-08); without one, clients
    that send a fixed token still work.
    """
    if not settings.oidc_configured:
        if settings.oidc_issuer or settings.oidc_audience or settings.oidc_public_url:
            logger.warning(
                "OIDC auth is half-configured (OIDC_ISSUER and OIDC_AUDIENCE must be "
                "set together); running without authentication"
            )
        return None, Caller.anonymous
    verifier = JWTVerifier(
        jwks_uri=discover_jwks_uri(settings.oidc_issuer),
        issuer=settings.oidc_issuer,
        audience=settings.oidc_audience,
    )
    if settings.oidc_public_url:
        return (
            RemoteAuthProvider(
                token_verifier=verifier,
                authorization_servers=[settings.oidc_issuer],
                base_url=settings.oidc_public_url,
            ),
            token_resolver,
        )
    return verifier, token_resolver
