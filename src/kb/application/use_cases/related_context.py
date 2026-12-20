"""Related context around one thing, through a read-only door (FR-REL-06).

"What depends on X?", "who owns the payments gateway?" -- one hop, both
directions, capped (NFR-GRP-06). Everything comes back as compact context:
an edge with its kind, direction and provenance; chunk neighbours as their
excerpt text, never the whole document (FR-CHK-03); every node linked to its
catalog record, which supplies the path and ends in the fetch hint.

Fail closed twice over: the queried entry reads not-found when the caller
cannot see it, and an edge is returned only when the caller can see **both**
endpoints (FR-REL-06) -- an invisible endpoint hides the whole edge, in
either direction, so neither the relation nor its target is revealed.
"""

from __future__ import annotations

from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict

from kb.application.ports.entry_store import EntryStore
from kb.application.ports.graph_store import GraphStore
from kb.domain.content import clamp_offset
from kb.domain.entry import fetch_hint_for
from kb.domain.visibility import Caller

#: Bounded like every read here: the store caps regardless, and a dense hub
#: must not be able to stall a question (NFR-GRP-06).
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
#: The queried entry's own excerpts -- compact context around the thing
#: asked about (FR-CHK-03, FR-CHK-05).
CHUNK_LIMIT = 5
#: How much of a claim's source text the context carries (FR-REL-12): the
#: claim in its own words, not the paragraph around it. The stored chunk
#: keeps its full text; the door serves this much, so the claim's source can
#: still be walked to afterwards.
EXCERPT_CHARS = 140


class NeighborPayload(BaseModel):
    """One relation as context: the claim, its provenance, and where to read
    the other side."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    #: `out` when the queried entry is the subject, `in` when it is the
    #: object.
    direction: str
    other: dict[str, Any]
    #: The entry whose text made the claim, and the chunk position it was
    #: read from when known (FR-REL-03).
    prov_entry_id: str
    prov_position: int | None = None
    #: The excerpt the claim was read from, when the position is known --
    #: the claim in its own words, not a summary of the whole document.
    prov_excerpt: str | None = None


class RelatedView(BaseModel):
    """The answer shape of `kb_related`: the entry, its bounded relations,
    and its own positioned excerpts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry: dict[str, Any]
    fetch: dict[str, Any] | None = None
    neighbors: tuple[NeighborPayload, ...] = ()
    chunks: tuple[dict[str, Any], ...] = ()
    #: Where the next page of neighbours starts, null on the last page
    #: (FR-REL-13) -- the same paging contract `kb_get` keeps for text.
    next_offset: int | None = None


class RelatedContext:
    def __init__(self, store: EntryStore, graph: GraphStore) -> None:
        self._store = store
        self._graph = graph

    def execute(
        self,
        entry_id: str,
        *,
        kinds: Sequence[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        caller: Caller | None = None,
    ) -> RelatedView | None:
        """The relation question's answer, or None when the entry does not
        exist *or* the caller may not see it -- one answer on purpose."""
        caller = caller or Caller.anonymous()
        entry = self._store.get_visible(entry_id, caller)
        if entry is None:
            return None

        limit = min(limit or DEFAULT_LIMIT, MAX_LIMIT)
        offset = clamp_offset(offset or 0)
        # One row past the page tells whether there is a next one, without a
        # count query (FR-REL-13).
        neighbors = self._graph.neighbors(
            entry_id, kinds=kinds, limit=limit + 1, offset=offset, caller=caller
        )
        has_more = len(neighbors) > limit
        neighbors = neighbors[:limit]
        payloads: list[NeighborPayload] = []
        for neighbor in neighbors:
            other = self._store.get_visible(neighbor.other_entry_id, caller)
            if other is None:
                # The store already filtered; this is the same rule applied
                # to the payload, so a race between the two reads fails
                # closed instead of serving a title for an invisible node.
                continue
            payloads.append(
                NeighborPayload(
                    kind=neighbor.edge.kind,
                    direction=neighbor.direction,
                    other={
                        "id": other.id,
                        "title": dict(other.title),
                        "fetch": fetch_hint_for(
                            other.id, other.location,
                            has_content=neighbor.other_entry_id in self._store.content_ids([other.id]),
                        ),
                    },
                    prov_entry_id=neighbor.edge.prov_entry_id,
                    prov_position=neighbor.edge.prov_position,
                    prov_excerpt=self._excerpt(
                        neighbor.edge.prov_entry_id, neighbor.edge.prov_position
                    ),
                )
            )

        chunks = tuple(
            {"position": chunk.position, "text": chunk.text}
            for chunk in self._graph.chunks_of(entry_id, limit=CHUNK_LIMIT)
        )
        return RelatedView(
            entry={"id": entry.id, "title": dict(entry.title)},
            fetch=fetch_hint_for(
                entry.id, entry.location,
                has_content=entry_id in self._store.content_ids([entry_id]),
            ),
            neighbors=tuple(payloads),
            chunks=chunks,
            next_offset=offset + limit if has_more else None,
        )

    def _excerpt(self, prov_entry_id: str, position: int | None) -> str | None:
        """The chunk a claim was read from, when the position is known.
        Chunk positions are contiguous from 1, so a position within the
        entry's chunks is the last of the first `position` of them. Served
        bounded (FR-REL-12): cut at a word boundary, marked with the ellipsis
        so the cut is visible; the stored chunk keeps its full text."""
        if position is None:
            return None
        chunks = self._graph.chunks_of(prov_entry_id, limit=position)
        if len(chunks) != position:
            return None
        text = chunks[-1].text
        if len(text) <= EXCERPT_CHARS:
            return text
        cut = text.rfind(" ", 0, EXCERPT_CHARS)
        return text[: cut if cut > 0 else EXCERPT_CHARS].rstrip() + "…"