"""Chunk one document's body into positioned excerpts (FR-CHK-01…05).

The graph layer's derived document text: short excerpts at 1-based positions,
written by the sync funnel and nothing else. A changed document replaces its
chunks wholesale; a document with no usable text gets none, and the count is
reported, not raised (spec 009, edge cases).
"""

from __future__ import annotations

from kb.application.ports.graph_store import GraphStore
from kb.application.ports.knowledge_source import SourceDocument
from kb.domain.graph import Chunk, chunk_text


class ChunkDocument:
    def __init__(self, graph: GraphStore) -> None:
        self._graph = graph

    def execute(self, entry_id: str, document: SourceDocument) -> int:
        """Write the document's chunks at their positions. Returns how many
        were written -- zero is an answer, not a failure."""
        chunks = tuple(
            Chunk(entry_id=entry_id, position=position, text=text)
            for position, text in enumerate(chunk_text(document.body), start=1)
        )
        self._graph.put_chunks(entry_id, chunks)
        return len(chunks)