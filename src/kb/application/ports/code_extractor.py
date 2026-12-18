"""Turning one repository's archive into a validated code map (specs/010-
cross-repo-facts).

The extractor is a swappable adapter: the port takes archive bytes and a
commit, and returns a `CodeMapDraft` -- structure and evidence pointers,
never code text. The specific tool and its output schema stop at the
adapter boundary (the spec's assumption); the recovery pass that recovers
endpoints, jobs and call-site url references is part of this port's work,
because the tool alone drops URL literals (spike finding, plan P-2).

Implementations live in `kb.adapters`; the tool itself is a deployment
detail -- its absence is `ExtractionUnavailable`, recorded per repository,
never fatal (FR-CGR edge cases, constitution XIV).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from kb.domain.code_graph import CodeMapDraft


class ExtractionUnavailable(RuntimeError):
    """The extraction tool is not installed on this host. Recorded and
    reported per repository; the run finishes without the code layer."""


@runtime_checkable
class CodeExtractor(Protocol):
    """One repository's archive in, one validated map out."""

    def extract(self, archive: bytes, *, project: str, commit: str) -> CodeMapDraft:
        """Materialize `archive`, run the tool, and validate its output into
        a draft keyed by `commit`. Raises `ExtractionUnavailable` when the
        tool is absent; any other failure surfaces to the caller, which
        records it per repository and carries on."""
        ...