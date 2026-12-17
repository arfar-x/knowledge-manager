"""Typed relations at sync time, inside the single funnel (FR-REL-01).

The write path behind `reconcile_document`: a document's claims go through
the model (only on a cache miss), are validated triple by triple against the
configured vocabulary (FR-REL-02), have their endpoints resolved to entry ids
against the catalog (FR-REL-07), and are stored with provenance -- and the
whole validated result is cached keyed by what produced it, so a rebuild or
a re-sync of an unchanged document costs no model call (FR-REL-08).

Failure is degraded, never fatal: an endpoint error on one document yields a
failed outcome that the run reports and moves past (FR-REL-05).
"""

from __future__ import annotations

import logging
from typing import Sequence

from pydantic import BaseModel, ConfigDict, ValidationError

from kb.application.ports.entry_store import EntryStore
from kb.application.ports.extractor import EntityCandidate, RelationExtractor
from kb.application.ports.graph_store import GraphStore
from kb.application.ports.knowledge_source import SourceDocument
from kb.domain.entry import Entry
from kb.domain.graph import Edge, Extraction, Triple, Vocabulary, resolve_names
from kb.domain.text import normalize
from kb.domain.visibility import Caller

logger = logging.getLogger("kb.extract")

#: Extraction runs for the scheduler, an operator tool that sees every source
#: (FR-VIS-12): endpoints resolve against the whole catalog, never one
#: caller's slice.
_OPERATOR = Caller.operator_tool()

#: How wide the candidate search is per endpoint name. Resolution matches
#: strictly, so this only has to be generous enough that a name carried by an
#: alias or keyword is not ranked out before matching sees it.
RESOLVE_LIMIT = 50


class ExtractionOutcome(BaseModel):
    """What one document's extraction step did -- counted into the run
    report, never raised (FR-REL-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str
    #: The result came from the cache: no model call was made (FR-REL-08).
    cached: bool = False
    #: The model failed on this document. Skipped and reported, not fatal.
    failed: bool = False
    edges: int = 0
    #: Triples rejected by vocabulary or endpoint resolution -- counted,
    #: reported, never stored (FR-REL-02, FR-REL-07).
    rejected: int = 0


class ExtractRelations:
    def __init__(
        self, store: EntryStore, graph: GraphStore, extractor: RelationExtractor
    ) -> None:
        self._store = store
        self._graph = graph
        self._extractor = extractor

    def execute(
        self,
        document: SourceDocument,
        entry: Entry,
        vocabulary: Vocabulary,
        *,
        chunks: Sequence[str] = (),
    ) -> ExtractionOutcome:
        version = vocabulary.version()
        cached = self._graph.get_extraction(entry.id, entry.content_hash, version)
        if cached is not None:
            # A hit restores the edges from validated triples: same result,
            # no model call, no duplicate rows (FR-REL-08).
            self._graph.put_edges(entry.id, cached.triples)
            return ExtractionOutcome(
                entry_id=entry.id, cached=True,
                edges=len(cached.triples), rejected=cached.rejected_count,
            )
        try:
            candidates = self._candidates(document, entry)
            draft = self._extractor.extract(
                document, vocabulary, chunks=chunks, candidates=candidates
            )
        except Exception as exc:  # noqa: BLE001 - one bad document, one report
            logger.warning("extracting relations from %s failed: %s", entry.id, exc)
            return ExtractionOutcome(entry_id=entry.id, failed=True)

        edges, rejected = self._validate(draft.triples, entry, vocabulary, candidates)
        self._graph.put_edges(entry.id, edges)
        self._graph.put_extraction(
            Extraction(
                entry_id=entry.id,
                content_hash=entry.content_hash,
                vocab_version=version,
                triples=edges,
                model=draft.model,
                rejected_count=rejected,
            )
        )
        # The entry's other cache rows -- an older version, an older
        # vocabulary -- must not keep serving edges (FR-REL-09).
        self._graph.prune_stale_extractions(
            entry.id, content_hash=entry.content_hash, vocab_version=version
        )
        return ExtractionOutcome(entry_id=entry.id, edges=len(edges), rejected=rejected)

    def _validate(
        self,
        triples: Sequence[Triple],
        entry: Entry,
        vocabulary: Vocabulary,
        candidates: Sequence[EntityCandidate] = (),
    ) -> tuple[tuple[Edge, ...], int]:
        """Vocabulary, then endpoint resolution, then shape -- each failure
        counted, never stored (FR-REL-02, FR-REL-07)."""
        edges: list[Edge] = []
        seen: set[tuple[str, str, str, int | None]] = set()
        rejected = 0
        allowed = frozenset(candidate.entry_id for candidate in candidates)
        for triple in triples:
            if not vocabulary.allows(triple.kind):
                rejected += 1
                continue
            subject = self._resolve_endpoint(triple.subject, triple.subject_id, allowed)
            object_id = self._resolve_endpoint(triple.object, triple.object_id, allowed)
            if subject is None or object_id is None or subject == object_id:
                # Unresolved endpoints and self-claims leave no edge pointing
                # at nothing (FR-REL-07; the table rejects self-edges too).
                rejected += 1
                continue
            try:
                edge = Edge(
                    kind=triple.kind,
                    subject_entry_id=subject,
                    object_entry_id=object_id,
                    prov_entry_id=entry.id,
                    prov_position=triple.prov_position,
                )
            except ValidationError:
                rejected += 1
                continue
            key = (edge.kind, subject, object_id, edge.prov_position)
            if key in seen:
                # One row per claim: the same statement twice is one edge.
                continue
            seen.add(key)
            edges.append(edge)
        return tuple(edges), rejected

    #: The link-target pool (FR-REL-10): graph hubs plus title-similar
    #: entries. Bounded -- a prompt carries names, not a catalog.
    CANDIDATE_LIMIT = 40

    def _candidates(
        self, document: SourceDocument, entry: Entry
    ) -> tuple[EntityCandidate, ...]:
        """The most connected entries, then entries similar to this document's
        title, never the document's own: the model links mentions to real
        catalog entries instead of naming them in free text."""
        out: list[EntityCandidate] = []
        seen: set[str] = {entry.id}
        for node in self._graph.top_nodes(limit=self.CANDIDATE_LIMIT):
            if node.entry_id in seen:
                continue
            seen.add(node.entry_id)
            out.append(
                EntityCandidate(
                    entry_id=node.entry_id,
                    title=next(iter(node.title.values()), node.entry_id),
                )
            )
        for found in self._store.search(normalize(document.title), limit=10, caller=_OPERATOR):
            if found in seen:
                continue
            found_entry = self._store.get(found)
            if found_entry is None:
                continue
            seen.add(found)
            out.append(
                EntityCandidate(
                    entry_id=found,
                    title=next(iter(found_entry.title.values()), found),
                )
            )
        return tuple(out[: self.CANDIDATE_LIMIT])

    def _resolve_endpoint(
        self,
        name: str,
        linked_id: str | None = None,
        allowed: frozenset[str] = frozenset(),
    ) -> str | None:
        """A name to an entry id. A linked id (FR-REL-10) is honoured only
        when it is in the candidate set and the entry still exists; a name
        goes through the same normalization and strict matching the entity
        hub uses (FR-REL-07). The first match in ranked order wins; two
        distinct things sharing a name are KG-01, fixed in the sources."""
        if linked_id is not None and linked_id in allowed:
            linked = self._store.get(linked_id)
            if linked is not None and linked.deleted_at is None:
                return linked.id
        normalized = normalize(name or "")
        if not normalized:
            return None
        candidate_ids = self._store.search(
            normalized, limit=RESOLVE_LIMIT, caller=_OPERATOR
        )
        entries = [
            entry
            for entry in (self._store.get(entry_id) for entry_id in candidate_ids)
            if entry is not None and entry.deleted_at is None
        ]
        matched = resolve_names(normalized, entries)
        return matched[0].id if matched else None