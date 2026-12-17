"""Deployment requirements that live in the compose file, the Dockerfile and the env template.

They are checked here because this is the suite that owns the spec they come
from: NFR-DEP-05 is a claim about which credential the query path is handed, and
a claim nobody checks is how a least-privilege role quietly becomes the owner's
during a refactor.

The compose file is parsed, not grepped: PyYAML is a dependency, and the file
uses anchors that a text match cannot see through.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from kb.application.use_cases.edit_sources import _PROTECTED_PREFIXES
from kb.config import AdminSettings, MissingSetting

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "kb"


@pytest.fixture(scope="module")
def services() -> dict:
    return yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]


def _environment(service: dict) -> dict[str, str]:
    environment = service.get("environment", {})
    if isinstance(environment, list):
        return dict(item.split("=", 1) for item in environment)
    return {key: str(value) for key, value in environment.items()}


def test_the_catalog_has_its_own_database_that_nothing_publishes(services):
    # Covers: NFR-DEP-01
    db = services["kb-db"]
    assert any(volume.startswith("kb_data:") for volume in db["volumes"])
    assert "ports" not in db, "the catalog database is reachable from the compose network only"
    assert "POSTGRES_PASSWORD" in _environment(db)["POSTGRES_PASSWORD"]


def test_the_database_is_plain_postgres(services):
    # Covers: NFR-DEP-01
    # Search is pg_trgm, which ships with the image. A special build would be a
    # dependency the schema does not have.
    assert services["kb-db"]["image"].startswith("postgres:")
    schema = (SRC / "adapters" / "outbound" / "sql" / "migrations" / "001_schema.sql").read_text(encoding="utf-8")
    assert "pg_trgm" in schema
    assert not re.search(r"CREATE EXTENSION[^;]*\bvector\b", schema)


def test_the_mcp_server_is_published_on_loopback_by_default(services):
    # Covers: NFR-DEP-02, NFR-CFG-06
    # There is no authentication on it yet: the address a deployment publishes it
    # on is the whole access control, so the default must not be the network.
    ports = services["kb-mcp"]["ports"]
    assert ports == ["${MCP_BIND:-127.0.0.1}:${MCP_PORT:-8322}:8322"]
    for name in ("kb-db", "kb-init", "kb-scheduler", "kb-cli"):
        assert "ports" not in services[name], f"{name} accepts nothing inbound"


def test_the_scheduler_is_its_own_service(services):
    # Covers: NFR-DEP-03
    # A full scrape runs for minutes; a search must never wait behind one.
    scheduler = services["kb-scheduler"]
    assert scheduler["command"] == ["python", "-m", "kb.adapters.inbound.scheduler"]
    assert "ports" not in scheduler
    # It writes, so it gets the owner credential -- unlike the query path.
    assert "POSTGRES_PASSWORD" in _environment(scheduler)["DATABASE_URL"]


def test_the_webhook_receiver_is_separate_and_off_by_default(services):
    # Covers: NFR-DEP-04
    webhook = services["kb-webhook"]
    assert webhook["profiles"] == ["webhook"], "opt-in: it is the only inbound port that accepts events"
    assert all(port.startswith("127.0.0.1:") for port in webhook["ports"])
    assert "WEBHOOK_SECRET" not in _environment(webhook), "the secret comes from .env, never the compose file"


def test_the_query_path_connects_as_the_read_only_role(services):
    # Covers: NFR-DEP-05
    url = _environment(services["kb-mcp"])["DATABASE_URL"]
    assert url.startswith("postgresql://kb_reader:")
    assert "POSTGRES_PASSWORD" not in url, "the query path must not get the owner credential"


def test_the_admin_console_is_separate_opt_in_and_holds_no_source_credentials(services):
    # Covers: NFR-DEP-08
    admin = services["kb-admin"]
    assert admin["profiles"] == ["admin"], "off unless asked for: it is a write-capable web surface"
    assert admin["ports"] == ["${ADMIN_BIND:-127.0.0.1}:${ADMIN_PORT:-8324}:8324"]
    # Handed exactly what it needs, never the whole environment: a web-facing
    # process must not be one `env_file` away from every source credential.
    assert "env_file" not in admin
    environment = _environment(admin)
    for prefix in ("CONFLUENCE_", "JIRA_", "GITLAB_", "GITLAB_", "WEBHOOK_SECRET"):
        assert not any(name.startswith(prefix) for name in environment), prefix
    # Its own least-privilege role -- not the owner's, not the query path's.
    url = environment["DATABASE_URL"]
    assert url.startswith("postgresql://kb_admin:")
    assert "POSTGRES_PASSWORD" not in url and "READER_PASSWORD" not in url
    # It refuses to start without a token rather than serve without one. The
    # refusal is the console's own: compose interpolates every service, so a `:?`
    # guard here would break `up` for everyone who has not enabled the console.
    assert environment["ADMIN_TOKEN"] == "${ADMIN_TOKEN:-}"
    with pytest.raises(MissingSetting):
        AdminSettings.from_env({})
    # The capabilities still go; no-new-privileges does not: some runtimes
    # (snap Docker on old kernels) EPERM every exec under it, and the console
    # must start on those too.
    assert admin["cap_drop"] == ["ALL"] and admin["cap_add"] == ["DAC_OVERRIDE"]
    assert "no-new-privileges:true" not in admin.get("security_opt", [])
    assert "/health" in " ".join(admin["healthcheck"]["test"])


def test_the_other_services_are_untouched_by_the_console(services):
    # Covers: NFR-DEP-08
    for name in ("kb-mcp", "kb-scheduler", "kb-cli", "kb-webhook"):
        assert not any(key.startswith("ADMIN") for key in _environment(services[name])), name


def test_the_catalog_survives_without_the_console_image(services):
    # Covers: NFR-DEP-11
    # The console is its own image, from its own Dockerfile target: the default
    # image carries no web app and no console dependency.
    assert services["kb-admin"]["image"] != services["kb-mcp"]["image"]
    assert services["kb-admin"]["build"]["target"] == "admin"
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    server = dockerfile[dockerfile.index("FROM base AS server") : dockerfile.index("FROM base AS admin")]
    assert "--extra admin" not in server and "/web/dist" not in server
    for name in ("kb-init", "kb-mcp", "kb-scheduler", "kb-cli", "kb-webhook"):
        assert services[name]["image"] == "knowledge-manager", name


def test_nothing_starts_before_init_has_finished(services):
    # Covers: NFR-DEP-10
    assert services["kb-init"]["command"] == ["python", "-m", "kb", "init"]
    for name in ("kb-mcp", "kb-scheduler", "kb-cli", "kb-webhook", "kb-admin"):
        assert services[name]["depends_on"]["kb-init"]["condition"] == "service_completed_successfully", name


# --- Configuration and environment (NFR-CFG) ---------------------------------

#: Variables the code accepts that are deliberately not operator-facing: they
#: only restate a default. Adding a name here is a decision that it should stay
#: that way -- otherwise document it in .env.example.
UNDOCUMENTED_TUNABLES = {"SEARCH_DEFAULT_LIMIT", "STALE_AFTER_HOURS", "TEST_DATABASE_URL"}


def _variables_the_code_reads() -> set[str]:
    names: set[str] = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        # An environment variable is spelled in full, in capitals, with an
        # underscore (TIMEZONE is the one single-word name).
        names |= set(re.findall(r'"([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"', text))
        names |= set(re.findall(r'"(TIMEZONE)"', text))
    # `BASE_URL` is the suffix a source kind prepends its own name to, and the
    # console's list of other components' variable families (ADMIN, POSTGRES, ...)
    # is made of prefixes: neither is a variable anything reads.
    return names - {"BASE_URL"} - set(_PROTECTED_PREFIXES)


def _assigned_or_commented(text: str) -> set[str]:
    """Names appearing as `NAME=` in an env template, commented out or not."""
    return set(re.findall(r"^(?:#\s?)?([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def test_the_env_template_documents_every_variable_the_code_reads():
    # Covers: NFR-CFG-02
    documented = _assigned_or_commented((ROOT / ".env.example").read_text(encoding="utf-8"))
    # Set to a literal by compose or the image, so an operator never supplies
    # them. A value forwarded from the operator's .env (`NAME: ${NAME}`) is not
    # that: it must be documented.
    provided = set(re.findall(r"\b([A-Z][A-Z0-9_]+):\s+(?!\$\{)[^\s#]", (ROOT / "compose.yaml").read_text(encoding="utf-8")))
    provided |= set(re.findall(r"\b([A-Z][A-Z0-9_]+)=", (ROOT / "Dockerfile").read_text(encoding="utf-8")))
    # Only names the code spells in full are checked, so an alias must be listed
    # in the template too (GITLAB_TOKEN beside GITLAB_TOKEN).
    missing = _variables_the_code_reads() - documented - provided - UNDOCUMENTED_TUNABLES
    assert not missing, f"read by the code but not documented in .env.example: {sorted(missing)}"


def test_the_query_path_gets_a_short_explicit_list_and_no_env_file(services):
    # Covers: NFR-CFG-03
    mcp = services["kb-mcp"]
    assert "env_file" not in mcp, "an env file would hand the query path the owner and source credentials"
    assert set(_environment(mcp)) == {
        "DATABASE_URL",
        "MCP_HOST",
        "MCP_PORT",
        "SUMMARY_LANGUAGES",
        "OIDC_ISSUER",
        "OIDC_AUDIENCE",
        "OIDC_PUBLIC_URL",
    }


def test_only_the_syncing_services_read_the_env_file(services):
    # Covers: NFR-CFG-04
    reading = {name for name, service in services.items() if "env_file" in service}
    assert reading == {"kb-scheduler", "kb-cli", "kb-webhook"}


def test_the_checkout_runs_on_its_own():
    # Covers: NFR-CFG-05
    for relative in (
        "compose.yaml",
        "Dockerfile",
        "pyproject.toml",
        "uv.lock",
        ".env.example",
        ".specify/memory/constitution.md",
        "docs/OPERATOR_GUIDE.md",
        "README.md",
        "AGENTS.md",
        "src/kb/resources/sources.yaml.example",
        "src/kb/adapters/outbound/sql/migrations/001_schema.sql",
    ):
        assert (ROOT / relative).exists(), f"{relative} is missing"


#: Names of the projects this module was extracted from: couplings, banned in
#: every file. Spelled in pieces so this file does not trip its own check.
_PARENT_NAMES = ("agent" + "flow", "libre" + "chat", "agent" + "-skills", "tele" + "gram")
_TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".toml", ".sql", ".example", ".ts", ".tsx", ".json", ".html", ".css", ".mjs", ""}
_SKIPPED = {".git", ".venv", "node_modules", "dist", ".pytest_cache", "__pycache__", ".todo"}
#: Identity-provider software kb documents. Naming one is documentation of a
#: supported integration, not a coupling (NFR-CFG-05): it is allowed in
#: operator material -- the docs, the provisioning scripts, their tests --
#: and banned everywhere else, where kb must stay provider-agnostic.
_PROVIDER_NAMES = ("keycloak",)
#: Top-level directories whose job is walking an operator through a setup.
#: Anything else defaults to banned, so a new directory cannot leak a name.
_OPERATOR_DIRS = {"docs", "scripts", "tests"}


def _skipped(path: Path) -> bool:
    return any(part in _SKIPPED or part.endswith(".egg-info") for part in path.parts)


def test_nothing_in_the_repository_names_a_parent_project():
    # Covers: NFR-CFG-05
    # A standalone service knows nothing about what deploys it. This is a guard
    # against the references creeping back in, not a style rule. A documented
    # identity provider is not a coupling, but only operator material may name
    # one: service code, configuration and deployment files stay generic.
    offenders: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or _skipped(path):
            continue
        if path.name in {"uv.lock", "package-lock.json"} or path.suffix not in _TEXT_SUFFIXES:
            continue
        rel = path.relative_to(ROOT)
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        hits = [name for name in _PARENT_NAMES if name in text]
        if rel.parts[0] not in _OPERATOR_DIRS:
            hits += [name for name in _PROVIDER_NAMES if name in text]
        if hits:
            offenders.append(f"{rel}: {hits}")
    assert not offenders, "\n".join(offenders)


def test_the_config_directory_ships_with_the_repository():
    # Covers: FR-INI-06
    # `kb-init` writes config/sources.yaml as CONTAINER_USER. If ./config does not exist
    # Docker creates it as root when the bind mount starts, and a non-root
    # CONTAINER_USER can then never write into it.
    keep = ROOT / "config" / ".gitkeep"
    assert keep.is_file()
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "config/sources.yaml" in ignored and ".gitkeep" not in ignored
