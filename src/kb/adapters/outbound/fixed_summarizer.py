"""The summarizers that never ask the model for what is already written
(specs/010-cross-repo-facts).

The code layer's `system` entries are pointers to a repository: their title,
summary and aliases are deterministic, so the write funnel -- the one path
that builds an entry (plan principle IV, FR-SYS-01) -- runs for them with a
summarizer that returns what the document carries and nothing else. The model
is never consulted about a location.

`CarriedDraftSummarizer` wraps whatever the deployment's real summarizer is:
documents carrying the deterministic draft short-circuit it, everything else
passes through untouched.
"""

from __future__ import annotations

from kb.application.ports.knowledge_source import SourceDocument
from kb.application.ports.summarizer import SummaryDraft
from kb.application.use_cases.index_repositories import CARRIED_DRAFT_KEY


class CarriedDraftSummarizer:
    """Implements `kb.application.ports.summarizer.Summarizer`."""

    def __init__(self, inner=None) -> None:  # noqa: ANN001 - Summarizer port
        self._inner = inner

    def draft(self, document: SourceDocument) -> SummaryDraft:
        raw = document.extra.get(CARRIED_DRAFT_KEY)
        if raw is not None:
            return SummaryDraft.model_validate_json(raw)
        if self._inner is None:
            # Nothing to describe the document with: catalogued under its
            # real title, the funnel's own fallback -- degraded, not lost.
            return SummaryDraft()
        return self._inner.draft(document)

    def __getattr__(self, name: str):
        # `check()` and anything else the real summarizer offers.
        return getattr(self._inner, name)