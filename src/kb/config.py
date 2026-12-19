"""Settings, read from the environment once and validated.

Deliberately not in `application/`: reading `os.environ` is I/O, and a use case
that reaches for a variable is a use case that can't be tested without one.
Everything here is resolved at startup and passed inward as arguments.

This is the **only module that reads the process environment** (enforced by
`tests/test_boundaries.py`). Everything else receives a value, or a mapping from
`process_environment()`, as an argument. One settings class per kind of process,
so each states exactly which variables it needs:

- `Settings` -- the query path (`kb-mcp`) and, extended with the sync fields, the
  scheduler and operator CLI.
- `ProvisionSettings` -- `kb init`.
- `WebhookSettings` -- the push-event receiver.

`sources.yaml` (the per-source configuration, with its own `${VAR}`
interpolation) is loaded by `kb.sources_config`, which takes its environment
from `process_environment()` as well.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def process_environment() -> Mapping[str, str]:
    """The environment this process was started with.

    A function rather than `os.environ` at each call site so that there is one
    place to look when asking "what can this process see".
    """
    return os.environ


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Postgres DSN for the catalog. The query path should be given the
    #: least-privilege role's credential (kb_reader), not the owner's -- see
    #: `kb init`.
    database_url: str = Field(min_length=1)
    #: How many hits `kb_search` returns when the caller doesn't say.
    default_limit: int = Field(default=8, ge=1, le=50)
    #: After this long unverified, an entry is reported as stale. Matches the
    #: `lazy_refresh.stale_after` default in the source config.
    stale_after_hours: float = Field(default=24.0, gt=0)
    #: Bind address for the MCP server. Defaults to loopback: a container needs
    #: 0.0.0.0 to be reachable through a published port, and compose sets that
    #: explicitly rather than it being the default here.
    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=8322, ge=1, le=65535)

    #: Where sources.yaml lives. Only sync and discovery read it; the MCP
    #: server never does, so a malformed source config cannot break search.
    sources_file: str = "/opt/config/sources.yaml"
    #: The summarizer: any OpenAI-compatible endpoint. Unset means sync still
    #: runs and catalogs documents under their real titles, undescribed --
    #: degraded rather than blocked.
    summarizer_url: str | None = None
    summarizer_model: str | None = None
    summarizer_api_key: str | None = None
    #: How long one model request may take, in seconds (FR-CFG-16). Summaries
    #: are not streamed -- the first byte arrives when the whole completion is
    #: generated -- so a slow model on a 6000-character document needs minutes,
    #: not the ~60 a chat UI would tolerate.
    summarizer_timeout: float = Field(default=600.0, gt=0)
    #: Which languages every entry is catalogued in. Two languages is what lets
    #: a question in one find a document written in the other.
    summary_languages: tuple[str, ...] = ("en",)
    #: IANA name, e.g. `UTC`. The only thing that depends on it is a
    #: scheduled time of day: `at: "03:00"` means 03:00 here, not 03:00 UTC.
    #: Everything else compares instants and is unaffected.
    timezone: str = "UTC"
    #: Caller authentication (FR-AUTH): an OIDC provider, known only through
    #: these. Auth turns on when the issuer and the audience are both set --
    #: a half-configured pair is logged and ignored, never half-enforced.
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    #: This server's own public URL. Optional: with it the server advertises
    #: protected-resource metadata (RFC 9728) so OAuth-capable clients can
    #: discover the issuer; without it fixed-token clients still work.
    oidc_public_url: str | None = None

    @field_validator("summarizer_url")
    @classmethod
    def _openai_compatible_base(cls, value: str | None) -> str | None:
        """A *base* URL, the way every OpenAI-compatible client means it.

        `https://host/v1` -- not the endpoint itself. Pasting
        `.../v1/chat/completions` out of a curl example is the obvious mistake,
        and appending the path again would produce a 404 at the first sync
        rather than at startup, so it is normalized here instead of rejected.
        """
        if value is None or not value.strip():
            return None
        url = value.strip().rstrip("/")
        for suffix in ("/chat/completions", "/completions"):
            if url.endswith(suffix):
                url = url[: -len(suffix)]
        if not url.startswith(("http://", "https://")):
            raise ValueError(
                f"{value!r} is not a URL -- point it at an OpenAI-compatible base, "
                "e.g. https://your-endpoint/v1"
            )
        return url

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        """Fail at startup with the name that was wrong, rather than scheduling
        a nightly job at an hour nobody chose."""
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                f"{value!r} is not a known timezone -- use an IANA name like "
                "UTC"
            ) from exc
        return value

    @field_validator("database_url")
    @classmethod
    def _looks_like_a_dsn(cls, value: str) -> str:
        if not value.startswith(("postgres://", "postgresql://")):
            raise ValueError("must be a postgresql:// DSN")
        return value

    @property
    def stale_after(self) -> timedelta:
        return timedelta(hours=self.stale_after_hours)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        """Build from the environment.

        Missing or malformed values fail here, at startup, with the variable
        named -- not on the first tool call hours later.
        """
        source = process_environment() if env is None else env
        values: dict[str, object] = {}
        for field, variable in (
            ("database_url", "DATABASE_URL"),
            ("default_limit", "SEARCH_DEFAULT_LIMIT"),
            ("stale_after_hours", "STALE_AFTER_HOURS"),
            ("mcp_host", "MCP_HOST"),
            ("mcp_port", "MCP_PORT"),
            ("sources_file", "SOURCES_FILE"),
            ("summarizer_url", "OPENAI_BASE_URL"),
            ("summarizer_model", "OPENAI_MODEL"),
            ("summarizer_api_key", "OPENAI_API_KEY"),
            ("summarizer_timeout", "SUMMARIZER_TIMEOUT_SECONDS"),
            ("summary_languages", "SUMMARY_LANGUAGES"),
            ("timezone", "TIMEZONE"),
            ("oidc_issuer", "OIDC_ISSUER"),
            ("oidc_audience", "OIDC_AUDIENCE"),
            ("oidc_public_url", "OIDC_PUBLIC_URL"),
        ):
            raw = source.get(variable)
            if raw not in (None, ""):
                values[field] = raw
        if "database_url" not in values:
            raise MissingSetting("DATABASE_URL")
        if isinstance(values.get("summary_languages"), str):
            # "en,fa" -- a list in an environment variable has to be spelled
            # somehow, and comma-separated is what every other tool here uses.
            values["summary_languages"] = tuple(
                part.strip() for part in values["summary_languages"].split(",") if part.strip()
            )
        return cls.model_validate(values)

    @property
    def tzinfo(self) -> tzinfo:
        return timezone.utc if self.timezone.upper() == "UTC" else ZoneInfo(self.timezone)

    @property
    def summarizer_configured(self) -> bool:
        return bool(self.summarizer_url and self.summarizer_model)

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_audience)


class ProvisionSettings(BaseModel):
    """What `kb init` needs beyond the catalog's own settings: the passwords the
    other database roles are given. Separate from `Settings` on purpose -- every
    service reads that one, and none of them should be handed these."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The MCP server's role (read-only; see `grants.sql`).
    reader_password: str = Field(min_length=1)
    #: The admin console's role. Unset means the console is not provisioned.
    admin_password: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ProvisionSettings":
        source = process_environment() if env is None else env
        if not source.get("READER_PASSWORD"):
            raise MissingSetting("READER_PASSWORD")
        return cls(
            reader_password=source["READER_PASSWORD"],
            admin_password=source.get("ADMIN_DB_PASSWORD") or None,
        )


class WebhookSettings(BaseModel):
    """What the push-event receiver needs, and nothing else.

    It has no source credentials and no summarizer: it only queues paths the
    scheduler then refreshes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Every request is checked against this. Without it the receiver refuses to
    #: start rather than accept unauthenticated events.
    secret: str = Field(min_length=1)
    #: Loopback by default; compose binds the container to 0.0.0.0 explicitly.
    host: str = "127.0.0.1"
    port: int = Field(default=8323, ge=1, le=65535)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WebhookSettings":
        source = process_environment() if env is None else env
        if not source.get("WEBHOOK_SECRET"):
            raise MissingSetting("WEBHOOK_SECRET")
        values: dict[str, object] = {"secret": source["WEBHOOK_SECRET"]}
        for field, variable in (("host", "WEBHOOK_HOST"), ("port", "WEBHOOK_PORT")):
            if source.get(variable):
                values[field] = source[variable]
        return cls.model_validate(values)


class MissingSetting(RuntimeError):
    """A required variable is unset. Carries the variable's name so both front
    doors can report it the same way."""

    def __init__(self, variable: str) -> None:
        self.variable = variable
        super().__init__(f"{variable} is not set")


class AdminSettings(BaseModel):
    """What the admin console needs beyond the catalog's own settings.

    A separate class on purpose: `Settings` is read by every service, and the
    admin token must not be a field any of them could be handed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The shared secret that opens the console when SSO is not configured
    #: (FR-ADM-01). Long enough that guessing it is not a plan;
    #: `openssl rand -hex 24` makes one. Retired when SSO is live (FR-AUTH-09).
    token: str | None = None
    #: Loopback by default. The container needs 0.0.0.0 to be reachable through
    #: its published port, and compose sets that explicitly.
    host: str = "127.0.0.1"
    port: int = Field(default=8324, ge=1, le=65535)
    #: Where the built single-page app lives.
    static_dir: str = "/opt/kb/web"
    #: Hours a login lasts. Not a security boundary on its own -- changing the
    #: token ends every session at once.
    session_hours: float = Field(default=12.0, gt=0, le=168)
    #: Mark the cookie `Secure`. Off by default because the console serves plain
    #: HTTP on a loopback address; turn it on behind a TLS-terminating proxy.
    cookie_secure: bool = False
    #: Addresses whose `X-Forwarded-For` is believed, comma separated (or `*`).
    #: Empty means nobody's: the client is whoever connected. Behind a reverse
    #: proxy this must name the proxy, or every visitor is the proxy and five
    #: wrong guesses from anyone lock everyone out of the login.
    forwarded_allow_ips: str = ""
    #: Console SSO (FR-AUTH-09): the provider, and this console's client among
    #: its users. The provider is the one the MCP front names -- `OIDC_ISSUER`
    #: is shared; the client credentials below are the console's alone. The
    #: three ADMIN_ values turn SSO on together or not at all; a
    #: half-configured console refuses to start rather than half-enforce.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    #: Only a confidential client needs one: with PKCE the console may stay
    #: public, and then this stays empty.
    oidc_client_secret: str | None = None
    #: Signs the session cookie when SSO is live, in place of the token.
    session_secret: str | None = None
    #: This console's public URL. The provider must have the redirect URI
    #: registered as exactly `ADMIN_PUBLIC_URL` + `/auth/callback`.
    public_url: str | None = None

    @field_validator("token")
    @classmethod
    def _long_enough(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value.strip()) < MIN_ADMIN_SECRET_LENGTH:
            raise ValueError(
                f"ADMIN_TOKEN must be at least {MIN_ADMIN_SECRET_LENGTH} characters -- "
                "generate one with `openssl rand -hex 24`"
            )
        return value.strip()

    @field_validator("session_secret")
    @classmethod
    def _secret_long_enough(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value.strip()) < MIN_ADMIN_SECRET_LENGTH:
            raise ValueError(
                f"ADMIN_SESSION_SECRET must be at least {MIN_ADMIN_SECRET_LENGTH} characters -- "
                "generate one with `openssl rand -hex 24`"
            )
        return value.strip()

    @field_validator("public_url")
    @classmethod
    def _absolute_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError(
                "ADMIN_PUBLIC_URL must be an absolute http(s) URL, e.g. https://kb.example.com"
            )
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "AdminSettings":
        """One credential path at a time: the token, or SSO in full (FR-AUTH-09)."""
        sso = {
            "ADMIN_OIDC_CLIENT_ID": self.oidc_client_id,
            "ADMIN_SESSION_SECRET": self.session_secret,
            "ADMIN_PUBLIC_URL": self.public_url,
        }
        if not any(sso.values()):
            if self.token is None:
                raise ValueError("ADMIN_TOKEN is required when console SSO is not configured")
            return self
        missing = [name for name, value in sso.items() if not value]
        if missing:
            raise ValueError(
                "console SSO is half-configured: "
                + ", ".join(missing)
                + " -- ADMIN_OIDC_CLIENT_ID, ADMIN_SESSION_SECRET and ADMIN_PUBLIC_URL must be set together"
            )
        if not self.oidc_issuer:
            raise ValueError("OIDC_ISSUER is required when console SSO is configured")
        return self

    @property
    def sso_live(self) -> bool:
        """Whether the console signs in through the provider (FR-AUTH-09)."""
        return bool(self.oidc_client_id and self.session_secret and self.public_url)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "AdminSettings":
        source = os.environ if env is None else env
        sso_present = any(
            (source.get(name) or "").strip()
            for name in ("ADMIN_OIDC_CLIENT_ID", "ADMIN_SESSION_SECRET", "ADMIN_PUBLIC_URL")
        )
        # The token stays required unless SSO is being configured at all: a
        # half-typed SSO block must not quiet the refusal (the validator below
        # names what is missing).
        if not sso_present and not (source.get("ADMIN_TOKEN") or "").strip():
            raise MissingSetting("ADMIN_TOKEN")
        values: dict[str, object] = {}
        for field, variable in (
            ("token", "ADMIN_TOKEN"),
            ("host", "ADMIN_HOST"),
            ("port", "ADMIN_PORT"),
            ("static_dir", "ADMIN_STATIC_DIR"),
            ("session_hours", "ADMIN_SESSION_HOURS"),
            ("forwarded_allow_ips", "ADMIN_FORWARDED_ALLOW_IPS"),
            ("oidc_issuer", "OIDC_ISSUER"),
            ("oidc_client_id", "ADMIN_OIDC_CLIENT_ID"),
            ("oidc_client_secret", "ADMIN_OIDC_CLIENT_SECRET"),
            ("session_secret", "ADMIN_SESSION_SECRET"),
            ("public_url", "ADMIN_PUBLIC_URL"),
        ):
            raw = source.get(variable)
            if raw not in (None, ""):
                values[field] = raw
        if (source.get("ADMIN_COOKIE_SECURE") or "").strip().lower() in {"1", "true", "yes", "on"}:
            values["cookie_secure"] = True
        return cls.model_validate(values)


MIN_ADMIN_SECRET_LENGTH = 32
