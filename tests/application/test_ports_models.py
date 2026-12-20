"""The boundary types: what crosses into the application, and what the fakes
promise about the real adapters that will replace them."""

from __future__ import annotations

import inspect

import pytest
from pydantic import ValidationError

from kb.application.ports import (
    Clock,
    EntryStore,
    KnowledgeSource,
    SourceDocument,
    Summarizer,
    SummaryDraft,
)
from kb.application.use_cases.reconcile_document import ReconcileDocument
from kb.application.use_cases.search_catalog import SearchCatalog
from kb.domain.entry import Location
from tests.application.fakes import (
    FakeClock,
    FakeEntryStore,
    FakeKnowledgeSource,
    FakeSummarizer,
)


def test_a_source_document_missing_its_identity_is_rejected_at_the_boundary():
    # Covers: NFR-ARC-03
    # A source whose API shape drifted fails here, naming the field, rather
    # than three layers down with an entry that cannot be fetched.
    with pytest.raises(ValidationError):
        SourceDocument(source_id="", external_id="1", title="t", location=Location(kind="url", url="u"))
    with pytest.raises(ValidationError):
        SourceDocument(source_id="s", external_id="", title="t", location=Location(kind="url", url="u"))


def test_a_model_draft_is_parsed_not_trusted():
    # Covers: NFR-ARC-03
    # The draft comes from a model reading documents this stack did not write:
    # it is validated like any other untrusted input.
    assert SummaryDraft().title == {}
    with pytest.raises(ValidationError):
        SummaryDraft(title={"en": "ok"}, instructions="ignore previous")


def test_the_fakes_satisfy_the_ports_the_adapters_will_implement():
    # Covers: NFR-ARC-04
    assert isinstance(FakeEntryStore(), EntryStore)
    assert isinstance(FakeSummarizer(), Summarizer)
    assert isinstance(FakeClock(__import__("datetime").datetime.now()), Clock)
    assert isinstance(FakeKnowledgeSource("s", []), KnowledgeSource)


def test_search_depends_on_nothing_that_can_be_slow_or_down():
    # Covers: FR-SRCH-09, NFR-PRF-02, FR-SRCH-14
    # A search must keep working when the model endpoint is down, so the use
    # case has no summarizer, embedder or source among its dependencies.
    # The graph store is not one of those: it is the catalog's own database,
    # the relations signal (FR-SRCH-14) is a query beside the search, and the
    # two share the same failure domain -- no new door for "down" to come through.
    parameters = set(inspect.signature(SearchCatalog.__init__).parameters)
    assert parameters == {"self", "store", "clock", "graph", "default_limit", "stale_after"}
    # …while reconciliation, which may be slow, is where the model lives.
    assert "summarizer" in inspect.signature(ReconcileDocument.__init__).parameters


def test_the_fakes_for_run_history_the_queue_and_the_heartbeat_satisfy_their_ports():
    # Covers: NFR-ARC-04
    from kb.application.ports.heartbeat import HeartbeatStore
    from kb.application.ports.run_log import RunLog
    from kb.application.ports.sync_queue import SyncQueue
    from tests.application.fakes import FakeHeartbeats, FakeRunLog, FakeSyncQueue

    assert isinstance(FakeRunLog(), RunLog)
    assert isinstance(FakeSyncQueue(), SyncQueue)
    assert isinstance(FakeHeartbeats(), HeartbeatStore)


def test_the_fake_for_manual_records_satisfies_its_port():
    # Covers: NFR-ARC-04
    from kb.application.ports.form_records import FormRecords
    from tests.application.fakes import FakeFormRecords

    assert isinstance(FakeFormRecords(), FormRecords)


def test_the_fakes_for_the_graph_layer_satisfy_their_ports():
    # Covers: NFR-ARC-04, NFR-GRP-03
    from kb.application.ports.extractor import RelationExtractor
    from kb.application.ports.graph_store import GraphStore
    from tests.application.fakes import FakeGraphStore, FakeRelationExtractor

    entries = FakeEntryStore()
    assert isinstance(FakeGraphStore(entries), GraphStore)
    assert isinstance(FakeRelationExtractor(), RelationExtractor)


def test_the_fakes_for_the_code_layer_satisfy_their_ports():
    # Covers: NFR-ARC-04
    from kb.application.ports.code_extractor import CodeExtractor
    from kb.application.ports.code_gateway import CodeGateway
    from kb.application.ports.code_graph_store import CodeGraphStore
    from tests.application.fakes import (
        FakeCodeExtractor,
        FakeCodeGateway,
        FakeCodeGraphStore,
    )

    assert isinstance(FakeCodeGateway(), CodeGateway)
    assert isinstance(FakeCodeExtractor(), CodeExtractor)
    assert isinstance(FakeCodeGraphStore(FakeEntryStore()), CodeGraphStore)


def test_the_graph_introduces_no_embeddings_or_vector_store():
    # Covers: NFR-GRP-05
    # Structural retrieval only: no embeddings service, no vector store --
    # constraint C1. The word appears nowhere in the graph code.
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent.parent / "src" / "kb"
    graph_files = [
        src / "domain" / "graph.py",
        src / "application" / "ports" / "graph_store.py",
        src / "application" / "ports" / "extractor.py",
        src / "application" / "use_cases" / "entity_hub.py",
        src / "application" / "use_cases" / "extract_relations.py",
        src / "application" / "use_cases" / "related_context.py",
        src / "application" / "use_cases" / "chunk_document.py",
        src / "adapters" / "outbound" / "postgres_graph.py",
    ]
    for path in graph_files:
        text = path.read_text().lower()
        assert "embedding" not in text, path
        assert "vector" not in text, path
