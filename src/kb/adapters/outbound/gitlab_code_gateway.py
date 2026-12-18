"""The code layer's fetch door: one repository's head and archive over the
GitLab API (specs/010-cross-repo-facts).

Read-only, on the same service account the document source uses (plan P-4):
`head` is the commits endpoint's first entry -- the same call the document
sync's checkpoint makes -- and `archive` the repository archive endpoint. No
git binary, no clone: one tarball per project per run, and the archive is
what the extractor materializes.

The token is the variable the source config names (`token_env`), read from
the environment by the factory that builds this -- never from the config
file, which carries only the name (FR-CFG-04).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import requests

from kb.sources_config import GitLabSource as GitLabSourceConfig


class GitLabCodeGateway:
    """Implements `kb.application.ports.code_gateway.CodeGateway`."""

    def __init__(
        self,
        config: GitLabSourceConfig,
        *,
        token: str | None = None,
        session: Any | None = None,
        timeout: float = 60.0,
        archive_timeout: float = 600.0,
    ) -> None:
        self._api = f"{config.base_url.rstrip('/')}/api/v4"
        self._timeout = timeout
        self._archive_timeout = archive_timeout
        self._session = session or requests.Session()
        if token:
            self._session.headers.update({"PRIVATE-TOKEN": token})

    def head(self, project: str, *, ref: str | None = None) -> str | None:
        params: dict[str, Any] = {"per_page": 1}
        if ref:
            params["ref_name"] = ref
        response = self._session.get(
            f"{self._api}/projects/{quote(project, safe='')}/repository/commits",
            params=params,
            timeout=self._timeout,
        )
        response.raise_for_status()
        commits = response.json() or []
        # No commits: an empty repository has no head, and the run skips it
        # rather than failing over a repository with nothing in it.
        return commits[0].get("id") if commits else None

    def archive(self, project: str, *, ref: str) -> bytes:
        response = self._session.get(
            f"{self._api}/projects/{quote(project, safe='')}/repository/archive",
            params={"sha": ref},
            timeout=self._archive_timeout,
        )
        response.raise_for_status()
        return response.content