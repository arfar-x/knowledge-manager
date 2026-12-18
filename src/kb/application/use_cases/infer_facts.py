"""Fact inference at sync time (specs/010-cross-repo-facts, US3).

The semantic pass: one source's stored graph goes to the pipeline, which
offers graded claims -- explicit where a contract artifact says so, inferred
where code analysis does -- and the use case keeps only what the
console-managed vocabulary allows (FR-FCT-05), storing the rest by its
stable key (FR-FCT-03). The pipeline is a port: the model is consulted here,
at sync, and never on a question path (NFR-CRF-03).

Failure is degraded, never fatal: an endpoint error is a report the sync
moves past (SC-007), not an exception that ends the run. The vocabulary check
lives here rather than in the models because the vocabulary is configuration
-- a `FactDraft` is valid on its own terms; whether its kind is allowed is a
question only the use case, holding the source's vocabulary, can answer.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, ConfigDict

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.ports.fact_pipeline import FactPipeline, InferenceContext
from kb.domain.code_graph import FactDraft
from kb.domain.graph import Vocabulary

logger = logging.getLogger("kb.facts")

#: How much of the source's graph the pipeline sees in one round. Bounded so
#: a dense repository cannot turn one inference into an unbounded prompt
#: (the walk caps' reasoning, plan P-7, applied to the inference surface).
GRAPH_LIMIT = 200


class FactInferenceReport(BaseModel):
    """What one inference round did -- counted into the run's log, never
    raised (the SC-007 shape: a failed semantic pass is reported and moved
    past, the structural layer untouched)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    #: Facts stored (new or updated by their stable key).
    stored: int = 0
    #: Claims rejected by the vocabulary check -- counted, never stored
    #: (FR-FCT-05, the FR-REL-02 pattern).
    rejected: int = 0
    #: Decisions cleared because the facts they judged moved (FR-FCT-04).
    decisions_cleared: int = 0
    #: The pipeline failed: reported, not fatal.
    failed: bool = False
    #: Nothing to infer: no vocabulary configured, or an empty graph.
    skipped: bool = False


class InferFacts:
    """Ports only: the store keeps, the pipeline infers. Which implementations
    those are stops at the composition root."""

    def __init__(self, store: CodeGraphStore, pipeline: FactPipeline) -> None:
        self._store = store
        self._pipeline = pipeline

    def execute(
        self,
        source_id: str,
        *,
        vocabulary: Vocabulary | None,
        instructions: str | None = None,
    ) -> FactInferenceReport:
        """One inference round over a source's stored graph.

        `instructions` is a correction round's fresh operator instructions
        (FR-COR-03): used for this one round and kept nowhere -- what is
        passed is all the pipeline ever hears of them."""
        if vocabulary is None or not vocabulary.kinds:
            # No closed vocabulary, no allowed kinds: nothing may be stored
            # (FR-FCT-05), so nothing is asked.
            return FactInferenceReport(source_id=source_id, skipped=True)
        graph = self._store.project_graph(source_id, limit=GRAPH_LIMIT)
        if not graph.nodes:
            return FactInferenceReport(source_id=source_id, skipped=True)
        try:
            drafts = self._pipeline.infer(
                InferenceContext(
                    source_id=source_id, graph=graph, kinds=vocabulary.kinds
                ),
                instructions=instructions,
            )
        except Exception as exc:  # noqa: BLE001 - one failed round, one report
            logger.warning("fact inference for %s failed: %s", source_id, exc)
            return FactInferenceReport(source_id=source_id, failed=True)

        allowed: list[FactDraft] = []
        rejected = 0
        for draft in drafts:
            if not vocabulary.allows(draft.kind):
                rejected += 1
                continue
            allowed.append(draft)
        report = self._store.upsert_facts(allowed) if allowed else None
        return FactInferenceReport(
            source_id=source_id,
            stored=report.stored if report else 0,
            rejected=rejected,
            decisions_cleared=report.decisions_cleared if report else 0,
        )
