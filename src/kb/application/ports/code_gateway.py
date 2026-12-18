"""Read-only access to a repository's code as an archive (specs/010-cross-repo-facts).

One small port, so the indexing use case never names a forge: the head commit
of a ref, and the whole tree at a commit as archive bytes. The document
source's port stays document-shaped -- this is the code layer's own fetch
door, built on the same read-only credentials (plan P-4).

Implementations live in `kb.adapters` and are constructed only in the
composition root or the source factory.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CodeGateway(Protocol):
    """Fetch a repository's code for extraction, read-only."""

    def head(self, project: str, *, ref: str | None = None) -> str | None:
        """The current head commit of `ref` (the default branch when None),
        or None when the repository has no commits."""
        ...

    def archive(self, project: str, *, ref: str) -> bytes:
        """The whole repository tree at `ref` (a commit SHA or a branch), as
        archive bytes. The caller hands them straight to the extractor."""
        ...