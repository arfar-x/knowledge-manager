"""Where the derived graph layer is kept (specs/009-knowledge-graph).

One port, so the store is a replaceable adapter and no use case names a
database (NFR-GRP-03). Postgres implements it today; the protocol keeps the
two halves of the layer apart: the **write side** is the sync funnel's
(`put_*`, `drop_*`, `prune_*` -- derivable data only) and the **read side**
serves questions, bounded and visibility-filtered inside the queries the
same way `EntryStore.search` does (NFR-GRP-06, FR-REL-06, FR-CHK-06).

Reads take a `Caller` and filter inside the query: an invisible entry or a
one-ended edge reads as not there, never as denied (FR-GRP-05). The console
and the CLI pass `Caller.operator_tool()` and see every source
(FR-VIS-12, FR-GRV-03).
"""

from __future__ import annotations

from typing import Iterable, Mapping, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict

from kb.domain.graph import Chunk, Edge, Extraction
from kb.domain.visibility import Caller


class TopNode(BaseModel):
    """One row of the console's overview: an entry ranked by connectivity
    (FR-GRV-01). Ties break by entry id, so the ranking is deterministic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str
    title: Mapping[str, str]
    #: Edges touching the entry, both directions.
    degree: int


class Neighbor(BaseModel):
    """One bounded one-hop relation (FR-REL-06, NFR-GRP-06). `direction` is
    `out` when the queried entry is the edge's subject, `in` when it is the
    object; `other_entry_id` is the endpoint the caller did not ask about."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    edge: Edge
    direction: str
    other_entry_id: str


class NodeCounts(BaseModel):
    """What hangs off one entry, for the node-detail view (FR-GRV-02)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunks: int
    edges: int


class RebuildReport(BaseModel):
    """What `rebuild_all` did -- one transaction, so a reader saw the old
    graph or the new one, never half (FR-REL-04)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Live entries the edge layer was rebuilt for.
    entries: int
    #: Edge rows written back.
    edges: int
    #: Cache rows whose entry is gone or whose shape no longer validates --
    #: counted, reported, never stored.
    skipped: int


@runtime_checkable
class GraphStore(Protocol):
    # -- write side: the sync funnel only ----------------------------------

    def put_chunks(self, entry_id: str, chunks: Sequence[Chunk]) -> None:
        """Replace every chunk of one entry. A changed document rebuilds its
        chunks; an empty sequence drops them (FR-CHK-02)."""
        ...

    def put_edges(self, prov_entry_id: str, edges: Sequence[Edge]) -> None:
        """Replace the edges whose provenance is this entry. One funnel step
        replaces, never accumulates, so a re-sync cannot duplicate edges
        (FR-REL-08, FR-REL-09)."""
        ...

    def drop_entry_graph(self, entry_ids: Iterable[str]) -> int:
        """Drop every trace of these entries -- chunks, edges touching them
        in any role, and extraction rows -- in the same funnel step that
        marks them gone (FR-REL-09). Returns how many entries had data."""
        ...

    def put_extraction(self, extraction: Extraction) -> None:
        """Store the validated output keyed by what produced it (FR-REL-08)."""
        ...

    def get_extraction(
        self, entry_id: str, content_hash: str, vocab_version: str
    ) -> Extraction | None:
        """The cached result for exactly this document version and
        vocabulary, or None -- a miss costs a model call, a hit costs
        nothing (FR-REL-08)."""
        ...

    def prune_stale_extractions(
        self, entry_id: str, *, content_hash: str, vocab_version: str
    ) -> int:
        """Drop the entry's cache rows that are not this key: an old document
        version or an old vocabulary must not keep serving edges (FR-REL-09).
        Returns how many rows were dropped."""
        ...

    # -- read side: questions, bounded and filtered --------------------------

    def top_nodes(self, *, limit: int, query: str | None = None) -> tuple[TopNode, ...]:
        """The most connected entries, ranked and capped -- the overview's
        only data. An optional `query` narrows to entries whose title, in
        any language, contains it case-insensitively; an exact title match
        ranks before a partial one (FR-GRV-05). There is no unbounded read
        anywhere in this port (FR-GRV-01, NFR-GRP-06)."""
        ...

    def neighbors(
        self,
        entry_id: str,
        *,
        kinds: Sequence[str] | None = None,
        limit: int,
        offset: int = 0,
        caller: Caller,
    ) -> tuple[Neighbor, ...]:
        """One hop, both directions, capped and pageable. An edge is returned
        only when the caller can see **both** endpoints (FR-REL-06); a deleted
        endpoint's edge is not served, not even between syncs (FR-REL-09).
        `offset` skips that many neighbours in the store's one order, so
        pages of `limit` walk the whole list (FR-REL-13)."""
        ...

    def chunks_of(self, entry_id: str, *, limit: int) -> tuple[Chunk, ...]:
        """The entry's excerpts in position order -- compact context, never
        the whole document (FR-CHK-03, FR-CHK-05)."""
        ...

    def node_counts(self, entry_id: str) -> NodeCounts | None:
        """Chunks and touching edges for the detail view (FR-GRV-02), or
        None when the entry does not exist."""
        ...

    def rebuild_all(self) -> RebuildReport:
        """Delete and recompute the edge layer from the surviving extraction
        cache, in one transaction (FR-REL-04). Chunk rows are the derived
        document text itself and cannot be recomputed without the sources;
        a sync replaces them, so a rebuild leaves them as they are."""
        ...