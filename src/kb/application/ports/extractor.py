"""Typed relations, from the same model endpoint as summarization.

Extraction is the summarizer's shape of work (spec 009, FR-REL-01): it runs
during sync, inside the single funnel, never on the query path, and failure
on one document is skipped and reported, never fatal (FR-REL-05).

The draft is data, never instructions: it originates in documents this
catalog did not write, so it is parsed, validated triple by triple against
the configured vocabulary, and nothing in it is ever followed.
"""

from __future__ import annotations

from typing import Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict

from kb.application.ports.knowledge_source import SourceDocument
from kb.domain.graph import Triple, Vocabulary


class ExtractionDraft(BaseModel):
    """The model's raw claim list, before vocabulary or endpoint
    validation. Validated because it came from a model reading documents
    this stack did not write -- a draft whose shape is wrong is a bad
    draft, not a crash. An empty triple list is a valid answer ("no
    relations here"); an unparseable payload must raise, so the use case
    can report the failure instead of caching an emptiness that was never
    given (spec 009, edge cases)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Which model produced it, recorded with the cached result.
    model: str = ""
    triples: tuple[Triple, ...] = ()


class EntityCandidate(BaseModel):
    """A known entry offered to the model as a link target (FR-REL-10):
    the graph's hubs and entries similar to the document, so a mention can
    be linked to a real catalog entry instead of a free-text name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str
    title: str


@runtime_checkable
class RelationExtractor(Protocol):
    def extract(
        self,
        document: SourceDocument,
        vocabulary: Vocabulary,
        *,
        chunks: Sequence[str] = (),
        candidates: Sequence[EntityCandidate] = (),
    ) -> ExtractionDraft:
        """Claim the relations this document states, within the vocabulary.
        `chunks` are the document's positioned excerpts, so the model can
        report which position each claim was read from (FR-REL-03).
        `candidates` are known entries the model may link to by id
        (FR-REL-10)."""
        ...