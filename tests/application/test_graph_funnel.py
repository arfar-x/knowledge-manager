"""The funnel is the only writer: chunks and edges follow the entry in, and
leave with it (FR-CHK-01, FR-CHK-02, FR-REL-01, FR-REL-09)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from kb.application.use_cases.reconcile_document import Action, ReconcileDocument
from kb.application.use_cases.sync_source import Mode, SyncSource
from kb.application.ports.extractor import ExtractionDraft
from kb.application.ports.knowledge_source import SourceDocument
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import Triple, Vocabulary
from tests.application.fakes import (
    FakeClock,
    FakeEntryStore,
    FakeGraphStore,
    FakeKnowledgeSource,
    FakeRelationExtractor,
    FakeSummarizer,
)

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
VOCAB = Vocabulary(kinds=("depends_on",))

BODY = (
    "Project X is the payments gateway this team runs. It carries every "
    "checkout in the storefront, it is the single place money enters and "
    "leaves, and every change to it is reviewed by the payments team before "
    "it ships.\n\n"
    "It depends on the refund retries service for money back. That service "
    "owns the retry schedule, the backoff policy and the ledger entries "
    "refunds write, so a gateway release and a retries release are "
    "coordinated through the same runbook.\n\n"
    "The operations runbook lives in the wiki space: on-call rotates weekly, "
    "alerts page immediately when the error rate crosses one percent, and "
    "the rollback procedure is rehearsed every quarter."
)


def make_document(**overrides) -> SourceDocument:
    base = dict(
        source_id="confluence-eng",
        external_id="10",
        title="Project X",
        body=BODY,
        location=Location(kind="confluence", ref={"page_id": "10"}, url="https://wiki/10"),
        type=EntryType.DOC,
        version="1",
        updated_at=NOW - timedelta(days=1),
    )
    return SourceDocument(**{**base, **overrides})


def wired():
    store = FakeEntryStore()
    graph = FakeGraphStore(store)
    clock = FakeClock(NOW)
    reconcile = ReconcileDocument(store, FakeSummarizer(), clock, graph=graph)
    return store, graph, clock, reconcile


# -- chunks (FR-CHK-01, FR-CHK-02, FR-CHK-05) ----------------------------------


def test_syncing_a_document_writes_its_chunks_at_their_positions():
    # Covers: FR-CHK-01, FR-CHK-05
    store, graph, _, reconcile = wired()
    result = reconcile.execute(make_document())
    entry_id = result.entry_id
    chunks = graph.chunks[entry_id]
    assert [c.position for c in chunks] == [1, 2, 3]
    assert all(c.entry_id == entry_id for c in chunks)
    # The chunks live in the derived layer only -- the entry itself carries
    # no excerpt field (FR-CHK-01).
    assert not hasattr(store.get(entry_id), "chunks")


def test_a_changed_document_rebuilds_its_chunks_wholesale():
    # Covers: FR-CHK-02
    store, graph, clock, reconcile = wired()
    entry_id = reconcile.execute(make_document()).entry_id
    assert len(graph.chunks[entry_id]) == 3

    changed = make_document(
        body="One short paragraph now.", version="2",
        updated_at=NOW,
    )
    result = reconcile.execute(changed)
    assert result.action is Action.UPDATED
    assert [c.text for c in graph.chunks[entry_id]] == ["One short paragraph now."]


def test_an_unchanged_document_leaves_the_chunks_alone():
    # Covers: FR-CHK-02
    # Same bytes: no rewrite, no second model call -- the cheap-sync rule
    # applies to the derived layer too.
    store, graph, clock, reconcile = wired()
    entry_id = reconcile.execute(make_document()).entry_id
    before = graph.chunks[entry_id]
    assert len(before) >= 2
    graph.put_chunks(entry_id, ())  # would be caught if the sync rewrote
    reconcile.execute(make_document())
    assert entry_id not in graph.chunks  # untouched: the wipe stayed


def test_a_document_with_no_usable_text_gets_no_chunks_and_no_error():
    # Covers: FR-CHK-01
    store, graph, _, reconcile = wired()
    result = reconcile.execute(make_document(body="   \n\n  "))
    assert result.action is Action.CREATED
    assert result.entry_id not in graph.chunks


# -- relations through the funnel (FR-REL-01, FR-REL-08) -----------------------


def test_extraction_runs_inside_the_funnel_and_caches_by_content():
    # Covers: FR-REL-01, FR-REL-08, NFR-GRP-02
    store = FakeEntryStore()
    store.upsert(_seed(store))  # the endpoint document extraction resolves against
    graph = FakeGraphStore(store)
    clock = FakeClock(NOW)
    extractor = FakeRelationExtractor(
        {
            "10": ExtractionDraft(
                triples=(Triple(kind="depends_on", subject="Project X", object="Refund retries"),)
            )
        }
    )
    reconcile = ReconcileDocument(
        store, FakeSummarizer(), clock, graph=graph, extractor=extractor
    )
    reconcile.execute(make_document(), vocabulary=VOCAB)
    assert len(graph.edges) == 1
    assert extractor.calls == ["10"]

    # Same bytes again: the cache answers, the model is not asked.
    reconcile.execute(make_document(), vocabulary=VOCAB)
    assert extractor.calls == ["10"]
    assert len(graph.edges) == 1


def test_a_source_without_a_vocabulary_extracts_nothing():
    # Covers: FR-REL-02
    store = FakeEntryStore()
    graph = FakeGraphStore(store)
    extractor = FakeRelationExtractor()
    reconcile = ReconcileDocument(
        store, FakeSummarizer(), FakeClock(NOW), graph=graph, extractor=extractor
    )
    reconcile.execute(make_document())  # no vocabulary at all
    assert extractor.calls == []
    assert graph.edges == []


# -- the vocabulary arriving later (FR-REL-11) ----------------------------------


def _wired_with_extractor():
    store = FakeEntryStore()
    store.upsert(_seed(store))  # the endpoint document extraction resolves against
    graph = FakeGraphStore(store)
    summarizer = FakeSummarizer()
    extractor = FakeRelationExtractor(
        {
            "10": ExtractionDraft(
                triples=(Triple(kind="depends_on", subject="Project X", object="Refund retries"),)
            )
        }
    )
    reconcile = ReconcileDocument(
        store, summarizer, FakeClock(NOW), graph=graph, extractor=extractor
    )
    return store, graph, summarizer, extractor, reconcile


def test_an_unchanged_document_is_extracted_when_the_vocabulary_arrives_later():
    # Covers: FR-REL-11
    # The documents were catalogued before the source had a vocabulary; the
    # sync that first sees one extracts them -- and pays only the extraction,
    # never a second summary of bytes already described.
    _, graph, summarizer, extractor, reconcile = _wired_with_extractor()
    reconcile.execute(make_document())  # catalogued, no vocabulary yet
    assert graph.edges == [] and extractor.calls == []
    assert summarizer.calls == ["10"]

    result = reconcile.execute(make_document(), vocabulary=VOCAB)

    assert result.action is Action.UNCHANGED and result.summarized is False
    assert summarizer.calls == ["10"]  # the summary was not re-paid for
    assert extractor.calls == ["10"]  # extracted, exactly once
    assert len(graph.edges) == 1


def test_an_unchanged_document_whose_cache_row_is_current_costs_nothing():
    # Covers: FR-REL-11, FR-REL-08
    # With a row for the current vocabulary version, the unchanged path stays
    # free: no model call, and the stored edges are not rewritten either.
    _, graph, _, extractor, reconcile = _wired_with_extractor()
    reconcile.execute(make_document(), vocabulary=VOCAB)
    assert extractor.calls == ["10"] and len(graph.edges) == 1

    reconcile.execute(make_document(), vocabulary=VOCAB)

    assert extractor.calls == ["10"]  # still one call: the cache answered


def test_changing_the_vocabulary_re_extracts_the_unchanged_documents():
    # Covers: FR-REL-11
    # A new kind list is a new cache version: the same bytes are re-extracted
    # under it, without a force run and without re-summarising.
    _, graph, summarizer, extractor, reconcile = _wired_with_extractor()
    reconcile.execute(make_document(), vocabulary=VOCAB)
    assert extractor.calls == ["10"]

    wider = Vocabulary(kinds=("depends_on", "owned_by"))
    result = reconcile.execute(make_document(), vocabulary=wider)

    assert result.action is Action.UNCHANGED
    assert summarizer.calls == ["10"]  # never re-summarised
    assert extractor.calls == ["10", "10"]  # extracted again, under the new version
    assert len(graph.edges) == 1  # replaced, not duplicated


# -- deletion (FR-REL-09) -------------------------------------------------------


def test_a_missing_document_takes_its_graph_data_with_it():
    # Covers: FR-REL-09, FR-CHK-02
    store, graph, clock, reconcile = wired()
    entry_id = reconcile.execute(make_document()).entry_id
    assert entry_id in graph.chunks

    source = FakeKnowledgeSource("confluence-eng", [])
    sync = SyncSource(store, reconcile, clock, graph=graph)
    report = sync.execute(source, mode=Mode.FULL)
    assert report.missing == 1
    # Chunks, edges and cache rows all went in the same step.
    assert graph.chunks.get(entry_id) is None
    assert graph.extractions == {} or all(k[0] != entry_id for k in graph.extractions)


def _seed(store: FakeEntryStore) -> Entry:
    """The endpoint document extraction resolves against."""
    return Entry(
        id="confluence-eng:11",
        type=EntryType.DOC,
        title={"en": "Refund retries"},
        location=Location(kind="confluence", ref={"page_id": "11"}, url="https://wiki/11"),
        source_id="confluence-eng",
    )