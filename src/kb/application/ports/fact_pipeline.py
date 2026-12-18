"""The fact inference pipeline: the semantic pass at sync time
(specs/010-cross-repo-facts, FR-FCT-01…02).

One port, so the pipeline is a replaceable adapter and no use case names a
model. The implementation consults contract artifacts first (explicit grade)
and the model only for what code analysis leaves open -- and the model is
consulted at sync only, never on a question path (NFR-CRF-03). The port's
contract carries the graded drafts out; validation of what came back is the
pipeline adapter's job (a draft is data, never followed) and the vocabulary
check is the use case's (FR-FCT-05).

Failure is degraded, never fatal: an endpoint error yields an outcome the
sync reports and moves past (the SC-007 shape), which the use case turns into
a failed report rather than an exception.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from kb.application.ports.code_graph_store import ProjectGraph
from kb.domain.code_graph import FactDraft


class InferenceContext(BaseModel):
    """What the pipeline is asked about: one source's stored graph and the
    fact kinds it may return. The kinds travel with the question so the
    pipeline offers the closed vocabulary and nothing outside it (FR-FCT-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    graph: ProjectGraph
    kinds: tuple[str, ...] = ()


@runtime_checkable
class FactPipeline(Protocol):
    def infer(
        self, context: InferenceContext, *, instructions: str | None = None
    ) -> tuple[FactDraft, ...]:
        """The facts this source's code and contract artifacts yield.

        `instructions` is a correction round's fresh operator instructions
        (FR-COR-03): used for this one round, never kept for later ones --
        what the use case passes is all the pipeline ever hears of them.
        Explicit-grade drafts (derived from a contract artifact) must be
        marked `grade=explicit`; everything else is `inferred` and carries
        its confidence (FR-FCT-02)."""
        ...
