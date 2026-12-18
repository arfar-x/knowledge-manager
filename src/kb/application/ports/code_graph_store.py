"""Where the code layer is kept (specs/010-cross-repo-facts).

One port, so the store is a replaceable adapter and no use case names a
database (NFR-CRF-03). The write side is the indexing run's; the read side
serves questions, bounded and visibility-filtered inside the queries the
same way `GraphStore` does (FR-CGR-06, FR-ANS-04).

The split mirrors the entry graph's (009): `replace_map` stores the raw
validated map -- the rebuild source -- and `replace_graph` writes the
derived rows the indexing funnel resolved, one project at a time, in one
transaction. `rebuild_all` is the other way in: it re-derives the whole
layer from the stored maps alone, so the graph is fully derivable and
rebuildable (FR-CGR-05). Cross-repo matching -- a url reference against
every indexed repository's endpoints -- is resolved by the indexing use
case at build time (plan P-2) and folded into the edges it passes here;
`rebuild_all` runs the same matching over the stored maps.

Reads take a `Caller` and filter inside the query: a row the caller cannot
see reads as not there, never as denied. The console and the CLI pass
`Caller.operator_tool()` and see every source.
"""

from __future__ import annotations

from typing import Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict

from kb.domain.code_graph import (
    CodeEdge,
    CodeMapDraft,
    CodeNode,
    Confidence,
    Decision,
    Evidence,
    FactDraft,
    RepoMap,
)
from kb.domain.visibility import Caller


class ConsumerHit(BaseModel):
    """One hop of the impact walk: a node that consumes one of the targets,
    with the edge that connects them (FR-CGR-07). The evidence is the edge's
    -- the call site -- so an answer names where the consumption lives."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    consumer: CodeNode
    relation: str
    confidence: Confidence
    evidence: Evidence


class ProjectGraph(BaseModel):
    """One source's stored graph, bounded: what the inference pipeline reads
    at sync time. The nodes and the edges that name this source as their
    owner (cross-repo edges belong to the repository that made the call)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    nodes: tuple[CodeNode, ...] = ()
    edges: tuple[CodeEdge, ...] = ()


class FactWriteReport(BaseModel):
    """What one `upsert_facts` call did: the facts stored (new or updated by
    their stable key) and the decisions cleared because the evidence they
    judged moved (FR-FCT-03, FR-FCT-04)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stored: int = 0
    decisions_cleared: int = 0


class ReviewRow(BaseModel):
    """One fact in the console's review view: the claim as stored, plus the
    decision that still applies to it -- None while none does, which is what
    "pending" means (FR-COR-04)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact: FactDraft
    decision: Decision | None = None

    @property
    def fact_key(self) -> str:
        return self.fact.key

    @property
    def pending(self) -> bool:
        return self.decision is None


class CodeRebuildReport(BaseModel):
    """What `rebuild_all` did -- one transaction, so a reader saw the old
    layer or the new one, never half (FR-CGR-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Code maps the graph was rebuilt from.
    projects: int
    #: Node rows written back.
    nodes: int
    #: Edge rows written back (within-repo and cross-repo alike).
    edges: int
    #: Maps whose draft no longer validates -- counted, reported, never
    #: stored (the next sync re-extracts them).
    skipped: int


@runtime_checkable
class CodeGraphStore(Protocol):
    # -- write side: the indexing run only ----------------------------------

    def replace_map(
        self, source_id: str, project_path: str, *, commit: str, draft: CodeMapDraft
    ) -> None:
        """Store the validated map for this repository, replacing the one at
        another commit (FR-CGR-01). The map is the rebuild source: nothing is
        derived here, `rebuild_all` re-derives the graph from these alone."""
        ...

    def get_map_commit(self, source_id: str, project_path: str) -> str | None:
        """The commit the stored map was extracted from, or None. The cheap
        skip check: an unchanged commit costs no extraction (FR-CGR-01,
        SC-002)."""
        ...

    def stored_maps(self) -> tuple[RepoMap, ...]:
        """Every stored map -- the build-time matching surface: cross-repo
        matching needs every indexed repository's endpoints, including the
        ones this run did not touch (FR-CGR-04, plan P-2). Maps that no
        longer validate are skipped and never returned (FR-CGR-05)."""
        ...

    def replace_graph(
        self,
        source_id: str,
        project_path: str,
        *,
        commit: str,
        nodes: Sequence[CodeNode],
        edges: Sequence[CodeEdge],
    ) -> None:
        """Replace this project's derived node and edge rows in one
        transaction, so a reader sees the old layer or the new one, never a
        partial one (FR-CGR-05). The indexing funnel passes the rows resolved
        -- nodes as extracted, edges within-repo and cross-repo alike, each
        naming both ends -- and the store writes, never derives here."""
        ...

    def clear_project(self, source_id: str, project_path: str) -> int:
        """Drop a project's map, nodes and edges -- what a retired project
        leaves behind. Returns how many node rows went."""
        ...

    def rebuild_all(self) -> CodeRebuildReport:
        """Delete and rebuild the whole code graph from the stored maps, in
        one transaction: within-repo edges from each draft, cross-repo edges
        from url references matched against every indexed endpoint
        (FR-CGR-05). Maps that no longer validate are skipped and counted."""
        ...

    # -- read side: questions, bounded and filtered --------------------------

    def find_targets(
        self, query: str, *, caller: Caller, limit: int
    ) -> tuple[CodeNode, ...]:
        """The nodes a question names: an endpoint path, a node key or a
        symbol label, matched exactly and bounded. Invisible nodes are not
        returned, not flagged (FR-CGR-06, FR-ANS-04)."""
        ...

    def consumers_of(
        self, targets: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[ConsumerHit, ...]:
        """One hop: every node whose edge points into `targets`, with the
        connecting edge. A hit is returned only when the caller can see both
        the consumer and the target (the FR-REL-06 pattern, FR-ANS-04); one
        level at a time, so the walk's bounds live in the use case."""
        ...

    def successors_of(
        self, targets: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[ConsumerHit, ...]:
        """One hop the other way: every node an edge of `targets` points at,
        with the connecting edge -- the downstream of a trace. Same shape and
        same both-ends visibility rule as `consumers_of`; `consumer` is simply
        the node at the other end of the edge."""
        ...

    # -- the fact layer: inferred claims and the human lens (FR-FCT, FR-COR) --

    def project_graph(self, source_id: str, *, limit: int) -> "ProjectGraph":
        """One source's stored nodes and edges, bounded: the surface the
        inference pipeline reads at sync time. No caller filter -- inference
        runs for the scheduler, which sees every source (FR-VIS-12)."""
        ...

    def source_has_facts(self, source_id: str) -> bool:
        """Whether any stored fact names this source. The cheap guard that
        keeps a steady-state sync from re-asking the model when nothing
        changed, and a first (or retried) inference from waiting forever."""
        ...

    def upsert_facts(self, facts: Sequence[FactDraft]) -> FactWriteReport:
        """Store facts by their stable key (FR-FCT-03): a re-inference updates
        the row instead of duplicating it, and a decision judged against an
        older evidence version stops applying and is cleared here -- eagerly,
        at index time (FR-FCT-04, FR-COR-04)."""
        ...

    def get_fact(self, key: str) -> FactDraft | None:
        """One fact by its key, decisions aside. None when there is no such
        fact; the caller decides what that means (the console's 404)."""
        ...

    def store_decision(self, decision: Decision) -> None:
        """Store the decision beside the generated item, keyed
        `(item_kind, item_key)` (FR-COR-01): it survives regeneration and is
        applied on read until the evidence it judged moves."""
        ...

    def review_facts(
        self, *, caller: Caller, limit: int
    ) -> tuple[ReviewRow, ...]:
        """The review queue (FR-COR-04, FR-COR-05): the doubtful inferred
        facts, each with the decision that still applies to it -- None while
        none does. Explicit-grade facts never appear; they are live without
        review (FR-FCT-02). Pending is the absence of an applied decision,
        never a state: a fact whose evidence moved shows up pending again by
        construction."""
        ...

    def live_facts_for(
        self, nodes: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[FactDraft, ...]:
        """The facts an answer may rely on, for the nodes it names: a fact
        whose subject or object is one of the nodes (key or label). Live means
        explicit-grade, or judged and not rejected; an unjudged inferred fact
        is still waiting in the queue and is not live (FR-FCT-02). Visible
        exactly when every repository it names is (FR-ANS-04)."""
        ...
