"""Fact inference at sync time (specs/010-cross-repo-facts, US3).

The semantic pass's contract: explicit-grade facts (derived from a contract
artifact) stay live without review, doubtful inferred facts enter the review
queue with their evidence and confidence, a fact kind outside the
console-managed vocabulary is rejected and counted rather than stored, and
the fact key -- the identity a decision attaches to -- is stable across
re-inference, so a re-sync updates the row instead of duplicating it.

No model, no network: the pipeline is a port, and these tests drive it with
a fake (the US3 independent test's own shape).
"""

from __future__ import annotations

import pytest

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.ports.fact_pipeline import FactPipeline
from kb.application.use_cases.infer_facts import InferFacts
from kb.domain.code_graph import (
    CodeNode,
    Confidence,
    ContractGrade,
    Evidence,
    FactDraft,
)
from kb.domain.graph import Vocabulary
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeCodeGraphStore, FakeEntryStore, FakeFactPipeline

VOCAB = Vocabulary(kinds=("consumes", "serves", "relays", "produces", "conditions"))


def ev(file: str = "f.py", line: int = 1, blob: str = "b" * 40) -> Evidence:
    return Evidence(file=file, line=line, blob=blob)


def fd(
    kind: str,
    subject: str,
    object_: str,
    *,
    grade: ContractGrade = ContractGrade.INFERRED,
    confidence: float = 0.6,
    blob: str = "b" * 40,
    repos: tuple[str, ...] = ("git-a",),
) -> FactDraft:
    return FactDraft(
        kind=kind, subject=subject, object=object_, grade=grade,
        confidence=confidence, repos=repos, evidence=ev(blob=blob),
        evidence_at=blob,
    )


def seeded(*nodes: CodeNode) -> tuple[FakeEntryStore, FakeCodeGraphStore]:
    entries = FakeEntryStore()
    store = FakeCodeGraphStore(entries)
    store.nodes.extend(nodes)
    for n in nodes:
        entries.visibility.setdefault(n.source_id, SourceAccess())
    return entries, store


def node(source: str, project: str, key: str) -> CodeNode:
    return CodeNode(
        source_id=source, project_path=project, node_key=key,
        kind="function", label=f"{key}()", evidence=ev(),
    )


def infer(store, pipeline, source_id="git-a", *, vocabulary=VOCAB, instructions=None):
    return InferFacts(store, pipeline).execute(
        source_id, vocabulary=vocabulary, instructions=instructions
    )


def test_the_pipeline_sees_the_stored_graph_and_the_allowed_kinds():
    # Covers: FR-FCT-01
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    pipeline = FakeFactPipeline([fd("consumes", "fn_list", "/v1/things")])

    infer(store, pipeline)

    source_id, kinds, _ = pipeline.calls[0]
    assert source_id == "git-a"
    assert kinds == VOCAB.kinds
    graph = store.project_graph("git-a", limit=200)
    assert [x.node_key for x in graph.nodes] == ["fn_list"]


def test_explicit_grade_facts_stay_live_without_review():
    # Covers: FR-FCT-02
    # A contract artifact's facts are deterministic: stored and live at once,
    # never a row in the review queue.
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    pipeline = FakeFactPipeline(
        [fd("serves", "repo-a", "/v1/things", grade=ContractGrade.EXPLICIT, confidence=1.0)]
    )

    report = infer(store, pipeline)

    assert report.stored == 1 and report.rejected == 0
    assert store.get_fact(fd("serves", "repo-a", "/v1/things").key) is not None
    queue = store.review_facts(caller=Caller.operator_tool(), limit=50)
    assert queue == ()  # explicit-grade facts never appear (FR-FCT-02)
    live = store.live_facts_for(
        [node("git-a", "org/repo-a", "repo-a")], caller=Caller.operator_tool(), limit=10
    )
    assert len(live) == 1  # live without a decision


def test_doubtful_inferred_facts_enter_the_queue_with_evidence_and_confidence():
    # Covers: FR-COR-05, FR-FCT-02
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    doubtful = fd("consumes", "fn_list", "/v1/things", confidence=0.55)
    pipeline = FakeFactPipeline([doubtful])

    report = infer(store, pipeline)

    assert report.stored == 1
    queue = store.review_facts(caller=Caller.operator_tool(), limit=50)
    assert len(queue) == 1
    row = queue[0]
    assert row.fact == doubtful
    assert row.fact.confidence == 0.55
    assert row.fact.evidence == ev()  # the evidence rides into the queue
    assert row.decision is None  # pending: no decision stored yet
    # An unjudged inferred fact is not live: answers wait for the human.
    live = store.live_facts_for(
        [node("git-a", "org/repo-a", "fn_list")],
        caller=Caller.operator_tool(), limit=10,
    )
    assert live == ()


def test_a_kind_outside_the_vocabulary_is_rejected_and_counted():
    # Covers: FR-FCT-05
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    pipeline = FakeFactPipeline(
        [
            fd("consumes", "fn_list", "/v1/things"),
            fd("telekinesis", "fn_list", "/v1/things"),  # not in the vocabulary
        ]
    )

    report = infer(store, pipeline)

    assert report.stored == 1
    assert report.rejected == 1
    assert store.get_fact(fd("telekinesis", "fn_list", "/v1/things").key) is None


def test_the_fact_key_is_stable_across_reinference():
    # Covers: FR-FCT-03
    # The same claim at a moved commit updates the one row: the key is the
    # claim, never its evidence.
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    claim = fd("consumes", "fn_list", "/v1/things")

    infer(store, FakeFactPipeline([claim]))
    moved = fd(
        "consumes", "fn_list", "/v1/things",
        blob="c" * 40, confidence=0.7,
    )
    report = infer(store, FakeFactPipeline([moved]))

    assert report.stored == 1
    assert len(store.facts) == 1  # one row, updated -- never duplicated
    stored = store.get_fact(claim.key)
    assert stored is not None and stored.key == claim.key == moved.key
    assert stored.confidence == 0.7  # the new version is what is stored


def test_without_a_vocabulary_nothing_is_inferred():
    # Covers: FR-FCT-05
    # The kinds are a closed, console-managed set: a source that configured
    # none offers none, and the pipeline is never asked.
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    pipeline = FakeFactPipeline([fd("consumes", "fn_list", "/v1/things")])

    report = infer(store, pipeline, vocabulary=None)

    assert report.skipped is True
    assert pipeline.calls == []
    assert store.facts == {}


def test_a_failing_pipeline_is_reported_not_raised():
    # Covers: FR-FCT-01
    # SC-007: the model endpoint down degrades the semantic pass to a report;
    # the structural layer and the sync carry on.
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    pipeline = FakeFactPipeline(error=RuntimeError("endpoint down"))

    report = infer(store, pipeline)

    assert report.failed is True
    assert report.stored == 0
    assert store.facts == {}


def test_correction_instructions_ride_one_round():
    # Covers: FR-COR-03
    # The use case passes the correction's instructions to the pipeline for
    # this one round; keeping them is the pipeline's business, and the queue
    # blanks them (the scheduler test proves the blanking).
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    pipeline = FakeFactPipeline([])

    infer(store, pipeline, instructions="name the redirect target too")

    assert pipeline.calls[0][2] == "name the redirect target too"


def test_the_fake_pipeline_and_store_satisfy_their_ports():
    # Covers: FR-FCT-01
    assert isinstance(FakeFactPipeline([]), FactPipeline)
    entries, store = seeded(node("git-a", "org/repo-a", "fn"))
    assert isinstance(store, CodeGraphStore)


@pytest.mark.parametrize("confidence", [0.0, 1.0])
def test_confidence_is_carried_at_its_bounds(confidence):
    # Covers: FR-FCT-01
    n = node("git-a", "org/repo-a", "fn_list")
    entries, store = seeded(n)
    draft = fd("consumes", "fn_list", "/v1/things", confidence=confidence)

    infer(store, FakeFactPipeline([draft]))

    assert store.get_fact(draft.key).confidence == confidence
