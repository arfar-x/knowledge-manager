"""The code layer's fetch door: the head commit and the archive, over the
same read-only API the document sync uses (specs/010-cross-repo-facts).
"""

from __future__ import annotations

from typing import Any

import pytest

from kb.adapters.outbound.gitlab_code_gateway import GitLabCodeGateway
from kb.application.ports.code_gateway import CodeGateway
from kb.sources_config import GitLabSource
from tests.adapters.test_sources import StubResponse, StubSession


class BytesResponse(StubResponse):
    """The archive endpoint returns bytes, not JSON."""

    def __init__(self, content: bytes, status_code: int = 200) -> None:
        super().__init__(None, status_code)
        self.content = content


def gateway(responses: list) -> tuple[GitLabCodeGateway, StubSession]:
    config = GitLabSource(
        id="git-src", kind="gitlab", base_url="https://git.example.com/",
    )
    session = StubSession(responses)
    return GitLabCodeGateway(config, token="t", session=session), session


def test_the_gateway_satisfies_the_port():
    config = GitLabSource(id="git-src", kind="gitlab", base_url="https://git.example.com")
    assert isinstance(GitLabCodeGateway(config), CodeGateway)


def test_head_is_the_first_commit_of_the_ref():
    git, session = gateway([StubResponse([{"id": "ca1"}, {"id": "ca0"}])])
    assert git.head("org/a", ref="main") == "ca1"
    url, params = session.requests[0]
    assert url.endswith("/projects/org%2Fa/repository/commits")
    assert params == {"ref_name": "main", "per_page": 1}


def test_head_without_a_ref_asks_for_the_default_branch():
    git, session = gateway([StubResponse([{"id": "ca1"}])])
    assert git.head("org/a") == "ca1"
    assert session.requests[0][1] == {"per_page": 1}


def test_an_empty_repository_has_no_head():
    git, _ = gateway([StubResponse([])])
    assert git.head("org/a") is None


def test_a_failed_request_surfaces_to_the_caller():
    # The use case records it per repository and carries on; the adapter
    # does not swallow it.
    git, _ = gateway([StubResponse(None, status_code=404)])
    with pytest.raises(RuntimeError):
        git.head("org/gone")


def test_archive_returns_the_bytes_at_the_commit():
    git, session = gateway([BytesResponse(b"tarball-bytes")])
    assert git.archive("org/a", ref="ca1") == b"tarball-bytes"
    url, params = session.requests[0]
    assert url.endswith("/projects/org%2Fa/repository/archive")
    assert params == {"sha": "ca1"}


def test_the_token_is_sent_as_the_private_token_header():
    config = GitLabSource(id="git-src", kind="gitlab", base_url="https://git.example.com")
    session = StubSession([StubResponse([])])
    git = GitLabCodeGateway(config, token="secret", session=session)
    git.head("org/a")
    assert session.headers.get("PRIVATE-TOKEN") == "secret"