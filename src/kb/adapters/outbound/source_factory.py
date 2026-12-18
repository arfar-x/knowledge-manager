"""Build a live `KnowledgeSource` from its configuration entry.

Credentials come from the environment, never from `sources.yaml`, which
carries only the *name* of the variable to read. They belong to a **read-only
service account used by sync**, which is a different thing from the per-user
credentials an agent uses to read a document later: sync needs to see a space to
catalog it; a user needs permission to read the page itself, and that check
still happens at the source, as them.

Each source kind reads its own variables: `CONFLUENCE_*` or `JIRA_*`, a base URL plus
a PAT or a username and password.
"""

from __future__ import annotations

from typing import Mapping

from kb.application.ports.knowledge_source import KnowledgeSource
from kb.config import process_environment
from kb.sources_config import (
    AnySource,
    ConfluenceSource,
    GitLabSource,
    JiraSource,
)


class MissingCredential(RuntimeError):
    """A source is enabled but the environment has nothing to authenticate it
    with. Names every variable that would have worked."""

    def __init__(self, source_id: str, variables: tuple[str, ...]) -> None:
        self.source_id = source_id
        self.variables = variables
        super().__init__(
            f"source {source_id!r} needs one of: {', '.join(variables)} -- "
            "sync uses a read-only service account, set it in .env"
        )


def _first(env: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        value = env.get(name)
        if value:
            return value
    return None


def build_source(config: AnySource, env: Mapping[str, str] | None = None) -> KnowledgeSource:
    environment = process_environment() if env is None else env

    if isinstance(config, ConfluenceSource):
        from kb.adapters.outbound.confluence_source import ConfluenceKnowledgeSource

        base_url = _first(environment, "CONFLUENCE_BASE_URL")
        if not base_url:
            raise MissingCredential(config.id, ("CONFLUENCE_BASE_URL",))
        token = _first(environment, "CONFLUENCE_PAT")
        username = _first(environment, "CONFLUENCE_USERNAME")
        password = _first(environment, "CONFLUENCE_PASSWORD")
        if not token and not (username and password):
            raise MissingCredential(
                config.id, ("CONFLUENCE_PAT", "CONFLUENCE_USERNAME + CONFLUENCE_PASSWORD")
            )
        return ConfluenceKnowledgeSource(
            config,
            base_url=base_url,
            username=username,
            password=password,
            token=token,
            deployment=_first(environment, "CONFLUENCE_DEPLOYMENT_TYPE")
            or "server",
        )

    if isinstance(config, JiraSource):
        from kb.adapters.outbound.jira_source import JiraKnowledgeSource

        base_url = _first(environment, "JIRA_BASE_URL")
        if not base_url:
            raise MissingCredential(config.id, ("JIRA_BASE_URL",))
        token = _first(environment, "JIRA_PAT")
        username = _first(environment, "JIRA_USERNAME")
        password = _first(environment, "JIRA_PASSWORD")
        if not token and not (username and password):
            raise MissingCredential(
                config.id, ("JIRA_PAT", "JIRA_USERNAME + JIRA_PASSWORD")
            )
        return JiraKnowledgeSource(
            config, base_url=base_url, username=username, password=password, token=token
        )

    if isinstance(config, GitLabSource):
        from kb.adapters.outbound.gitlab_source import GitLabKnowledgeSource

        token = environment.get(config.token_env)
        if not token:
            # The config names the variable; the value lives in .env. A
            # self-hosted GitLab may allow anonymous reads of public projects,
            # but a catalog built from only what is public is a trap.
            raise MissingCredential(config.id, (config.token_env,))
        return GitLabKnowledgeSource(config, token=token)

    raise NotImplementedError(f"no adapter for source kind {config.kind!r}")


def credential_variables(config: AnySource) -> tuple[str, ...]:
    """Every variable `build_source` would read for this source, by name.

    For the scheduler's heartbeat: the console holds no credentials, so it asks
    the one process that does whether they are *set*. Names only -- reporting a
    value would turn a status page into a leak.
    """
    if isinstance(config, ConfluenceSource):
        prefix = "CONFLUENCE"
    elif isinstance(config, JiraSource):
        prefix = "JIRA"
    elif isinstance(config, GitLabSource):
        return (config.token_env,)
    else:
        return ()
    names: list[str] = []
    for suffix in ("BASE_URL", "PAT", "USERNAME", "PASSWORD"):
        names.append(f"{prefix}_{suffix}")
    return tuple(names)


def credential_presence(config: AnySource, env: Mapping[str, str] | None = None) -> dict[str, bool]:
    environment = process_environment() if env is None else env
    return {name: bool(environment.get(name)) for name in credential_variables(config)}


def build_code_gateway(config: GitLabSource, env: Mapping[str, str] | None = None):
    """The code layer's fetch door for a GitLab source (specs/010-cross-repo-
    facts): same read-only service account, same variable the config names --
    never a second credential."""
    from kb.adapters.outbound.gitlab_code_gateway import GitLabCodeGateway

    environment = process_environment() if env is None else env
    token = environment.get(config.token_env)
    if not token:
        raise MissingCredential(config.id, (config.token_env,))
    return GitLabCodeGateway(config, token=token)


def build_code_extractor():
    """The code extractor (specs/010-cross-repo-facts): the graphify tool on
    PATH. Its absence is `ExtractionUnavailable` at extraction time, recorded
    per repository -- building it never fails (plan P-10)."""
    from kb.adapters.outbound.graphify_extractor import GraphifyExtractor

    return GraphifyExtractor()


#: The kinds `build_source` can build -- what the console may add.
BUILDABLE_KINDS = ("confluence", "jira", "gitlab")


def missing_credentials(config: AnySource, seen: Mapping[str, bool]) -> list[str]:
    """What this source still needs, given which variables the scheduler can see.

    Mirrors `build_source`, which is the authority; this only lets the console
    warn before a sync fails for want of them. Names only.
    """
    def has(*names: str) -> bool:
        return any(seen.get(name) for name in names)

    if isinstance(config, (ConfluenceSource, JiraSource)):
        prefix = "CONFLUENCE" if isinstance(config, ConfluenceSource) else "JIRA"
        missing: list[str] = []
        if not has(f"{prefix}_BASE_URL"):
            missing.append(f"{prefix}_BASE_URL")
        if not (
            has(f"{prefix}_PAT")
            or (
                has(f"{prefix}_USERNAME")
                and has(f"{prefix}_PASSWORD")
            )
        ):
            missing.append(f"{prefix}_PAT (or {prefix}_USERNAME + {prefix}_PASSWORD)")
        return missing
    return [name for name, ok in seen.items() if not ok]
