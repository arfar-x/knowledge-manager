"""Typed relations at sync time: vocabulary, endpoint resolution, the cache,
and the bad-document rule (FR-REL-01…05, 07, 08; NFR-GRP-02)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kb.application.ports.extractor import ExtractionDraft
from kb.application.ports.knowledge_source import SourceDocument
from kb.application.use_cases.extract_relations import ExtractRelations
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import Edge, Triple, Vocabulary
from tests.application.fakes import FakeEntryStore, FakeGraphStore, FakeRelationExtractor

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
VOCAB = Vocabulary(kinds=("depends_on", "owned_by"))

PROJECT_X = Entry(
    id="confluence-eng:10",
    type=EntryType.DOC,
    title={"en": "Project X"},
    location=Location(kind="confluence", ref={"page_id": "10"}, url="https://wiki/10"),
    source_id="confluence-eng",
    content_hash="hash-x",
)
REFUNDS = Entry(
    id="confluence-eng:11",
    type=EntryType.DOC,
    title={"en": "Refund retries"},
    location=Location(kind="confluence", ref={"page_id": "11"}, url="https://wiki/11"),
    source_id="confluence-eng",
    content_hash="hash-r",
)


def make_document(**overrides) -> SourceDocument:
    base = dict(
        source_id="confluence-eng",
        external_id="10",
        title="Project X",
        body="Project X depends on Refund retries.",
        location=Location(kind="confluence", ref={"page_id": "10"}, url="https://wiki/10"),
        type=EntryType.DOC,
        version="1",
        updated_at=NOW - timedelta(days=1),
    )
    return SourceDocument(**{**base, **overrides})


def wired(drafts: dict | None = None, *, error: str | None = None, errors_on: set | None = None):
    store = FakeEntryStore()
    store.upsert(PROJECT_X)
    store.upsert(REFUNDS)
    graph = FakeGraphStore(store)
    extractor = FakeRelationExtractor(drafts or {}, error=error, errors_on=errors_on)
    return store, graph, extractor, ExtractRelations(store, graph, extractor)


def draft(*triples: Triple, model: str = "test-model") -> ExtractionDraft:
    return ExtractionDraft(model=model, triples=triples)


RESOLVED = draft(
    Triple(kind="depends_on", subject="Project X", object="Refund retries")
)


# -- vocabulary (FR-REL-02) ----------------------------------------------------


def test_a_triple_outside_the_vocabulary_is_rejected_and_counted():
    # Covers: FR-REL-02
    store, graph, _, extract = wired(
        {"10": draft(Triple(kind="invented", subject="Project X", object="Refund retries"))}
    )
    outcome = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert outcome.rejected == 1
    assert outcome.edges == 0
    assert graph.edges == []


# -- endpoint resolution (FR-REL-07, INV-1) ------------------------------------


def test_an_unresolved_endpoint_is_rejected_and_never_stored():
    # Covers: FR-REL-07
    # The graph holds no edge pointing at nothing.
    store, graph, _, extract = wired(
        {"10": draft(Triple(kind="depends_on", subject="Project X", object="Nowhere"))}
    )
    outcome = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert outcome.rejected == 1
    assert graph.edges == []


def test_a_self_claim_is_rejected():
    # Covers: FR-REL-07
    store, graph, _, extract = wired(
        {"10": draft(Triple(kind="depends_on", subject="Project X", object="Project X"))}
    )
    outcome = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert outcome.rejected == 1
    assert graph.edges == []


def test_a_resolved_triple_is_stored_with_provenance():
    # Covers: FR-REL-03, FR-REL-07
    store, graph, _, extract = wired(
        {
            "10": draft(
                Triple(
                    kind="depends_on",
                    subject="Project X",
                    object="Refund retries",
                    prov_position=2,
                )
            )
        }
    )
    outcome = extract.execute(make_document(), PROJECT_X, VOCAB, chunks=["a", "b"])
    assert outcome.edges == 1
    edge = graph.edges[0]
    assert edge.kind == "depends_on"
    assert edge.subject_entry_id == PROJECT_X.id
    assert edge.object_entry_id == REFUNDS.id
    # Provenance: the entry whose text produced it, and the chunk position.
    assert edge.prov_entry_id == PROJECT_X.id
    assert edge.prov_position == 2


def test_the_same_claim_twice_is_one_edge():
    # Covers: FR-REL-03
    store, graph, _, extract = wired(
        {
            "10": draft(
                Triple(kind="depends_on", subject="Project X", object="Refund retries"),
                Triple(kind="depends_on", subject="Project X", object="Refund retries"),
            )
        }
    )
    outcome = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert outcome.edges == 1
    assert len(graph.edges) == 1


# -- the cache (FR-REL-08, NFR-GRP-02, INV-4) ----------------------------------


def test_an_unchanged_document_costs_no_model_call_and_no_duplicate_edges():
    # Covers: FR-REL-08, NFR-GRP-02
    store, graph, extractor, extract = wired({"10": RESOLVED})
    first = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert first.cached is False
    assert extractor.calls == ["10"]

    second = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert second.cached is True
    assert second.edges == 1
    # The cache key is (entry, content hash, vocabulary): same bytes, same
    # vocabulary -- no second model call, no second set of edges.
    assert extractor.calls == ["10"]
    assert len(graph.edges) == 1


def test_a_changed_document_is_extracted_again():
    # Covers: FR-REL-08
    store, graph, extractor, extract = wired({"10": RESOLVED})
    extract.execute(make_document(), PROJECT_X, VOCAB)
    changed = PROJECT_X.model_copy(update={"content_hash": "hash-x2"})
    outcome = extract.execute(make_document(version="2"), changed, VOCAB)
    assert outcome.cached is False
    assert extractor.calls == ["10", "10"]


def test_a_vocabulary_change_invalidates_the_cache():
    # Covers: FR-REL-08
    store, graph, extractor, extract = wired({"10": RESOLVED})
    extract.execute(make_document(), PROJECT_X, VOCAB)
    new_vocab = Vocabulary(kinds=("depends_on", "owned_by", "blocks"))
    outcome = extract.execute(make_document(), PROJECT_X, new_vocab)
    assert outcome.cached is False
    assert len(extractor.calls) == 2


def test_stale_cache_rows_are_pruned_when_a_new_result_lands():
    # Covers: FR-REL-08, FR-REL-09
    store, graph, _, extract = wired({"10": RESOLVED})
    extract.execute(make_document(), PROJECT_X, VOCAB)
    assert len(graph.extractions) == 1
    changed = PROJECT_X.model_copy(update={"content_hash": "hash-x2"})
    extract.execute(make_document(version="2"), changed, VOCAB)
    # The old version's row must not keep serving edges.
    assert len(graph.extractions) == 1
    assert list(graph.extractions)[0][1] == "hash-x2"


# -- the bad-document rule (FR-REL-05) -----------------------------------------


def test_one_bad_document_is_skipped_and_reported_never_fatal():
    # Covers: FR-REL-05
    store, graph, _, extract = wired({"11": RESOLVED}, errors_on={"10"})
    outcome = extract.execute(make_document(), PROJECT_X, VOCAB)
    assert outcome.failed is True
    assert outcome.edges == 0
    assert graph.edges == []
    # …and the next document is still processed: nothing is poisoned.
    ok = extract.execute(make_document(external_id="11"), REFUNDS, VOCAB)
    assert ok.failed is False


# -- the funnel, not the query path (FR-REL-01) --------------------------------


def test_extraction_takes_the_document_not_the_caller():
    # Covers: FR-REL-01
    # Extraction runs while a document is reconciled: it is given the
    # document and the entry, and resolves endpoints against the whole
    # catalog (the operator's scope) -- there is no caller to pass, because
    # there is no question being asked.
    import inspect

    parameters = set(inspect.signature(ExtractRelations.execute).parameters)
    assert parameters == {"self", "document", "entry", "vocabulary", "chunks"}


# -- candidate linking (FR-REL-10) ---------------------------------------------

MEDIA = Entry(
    id="confluence-eng:12",
    type=EntryType.DOC,
    title={"en": "Media Service (FastAPI + Celery)"},
    location=Location(kind="confluence", ref={"page_id": "12"}, url="https://wiki/12"),
    source_id="confluence-eng",
    content_hash="hash-m",
)


def test_a_linked_id_resolves_a_name_that_matches_nothing():
    # Covers: FR-REL-10
    # "media service" is no entry's surface form, but the model linked the
    # mention to a candidate id, and that id is a real catalog entry.
    store, graph, extractor, use = wired(
        {
            "10": draft(
                Triple(
                    kind="depends_on",
                    subject="media service",
                    subject_id=MEDIA.id,
                    object="the ledger prose",
                    object_id=REFUNDS.id,
                )
            )
        }
    )
    store.upsert(MEDIA)
    graph.put_edges(
        MEDIA.id,
        (Edge(
            kind="depends_on",
            subject_entry_id=MEDIA.id,
            object_entry_id=REFUNDS.id,
            prov_entry_id=MEDIA.id,
        ),),
    )

    outcome = use.execute(make_document(), PROJECT_X, VOCAB)

    assert outcome.edges == 1 and outcome.rejected == 0
    assert any(
        e.prov_entry_id == PROJECT_X.id
        and e.subject_entry_id == MEDIA.id
        and e.object_entry_id == REFUNDS.id
        for e in graph.edges
    )


def test_an_id_outside_the_candidates_falls_back_to_the_name_and_may_still_miss():
    # Covers: FR-REL-10
    store, graph, extractor, use = wired(
        {
            "10": draft(
                Triple(
                    kind="depends_on",
                    subject="Project X",
                    object="nowhere",
                    object_id="confluence-eng:99",
                )
            )
        }
    )

    outcome = use.execute(make_document(), PROJECT_X, VOCAB)

    assert outcome.edges == 0 and outcome.rejected == 1


def test_the_candidate_pool_offers_hubs_and_similar_entries_but_never_self():
    # Covers: FR-REL-10
    store, graph, extractor, use = wired()
    store.upsert(MEDIA)
    graph.put_edges(
        MEDIA.id,
        (Edge(
            kind="depends_on",
            subject_entry_id=MEDIA.id,
            object_entry_id=REFUNDS.id,
            prov_entry_id=MEDIA.id,
        ),),
    )

    use.execute(make_document(), PROJECT_X, VOCAB)

    offered = {c.entry_id for c in extractor.last_candidates}
    assert MEDIA.id in offered and REFUNDS.id in offered and PROJECT_X.id not in offered