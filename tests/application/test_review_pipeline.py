"""The correction-feedback pipeline (specs/010-cross-repo-facts, US3).

A decision -- accept, reject or correct -- stored beside the generated item,
surviving regeneration, applied on read, and cleared when the item's evidence
moves (FR-COR-01). These tests prove the pipeline's contract at the store:
pending is the absence of an applied decision and never a state to clear, a
reject leaves the row intact and excludes it from answers, an accept makes an
inferred fact live, and a decision whose evidence version moved reads as
none -- eagerly cleared at index time, and guarded again on read.

No model, no network: the store is the fake, and the scheduler's carrying of
the queue requests is proved in tests/adapters/test_scheduler.py.
"""

from __future__ import annotations

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.domain.code_graph import (
    CodeNode,
    ContractGrade,
    Decision,
    DecisionAction,
    Evidence,
    FactDraft,
)
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeCodeGraphStore, FakeEntryStore

OPERATOR = Caller.operator_tool()


def ev(blob: str = "b" * 40) -> Evidence:
    return Evidence(file="f.py", line=1, blob=blob)


def fact(
    *,
    grade: ContractGrade = ContractGrade.INFERRED,
    blob: str = "b" * 40,
    repos: tuple[str, ...] = ("git-a",),
    subject: str = "fn_list",
    object_: str = "/v1/things",
) -> FactDraft:
    return FactDraft(
        kind="consumes", subject=subject, object=object_, grade=grade,
        confidence=0.6, repos=repos, evidence=ev(blob), evidence_at=blob,
    )


def decision(
    f: FactDraft,
    action: DecisionAction,
    *,
    correction: str | None = None,
    evidence_at: str | None = None,
) -> Decision:
    return Decision(
        item_kind="fact", item_key=f.key, action=action, correction=correction,
        evidence_at=evidence_at if evidence_at is not None else f.evidence_at,
        decided_by="operator",
    )


def seeded(*, visible=("git-a",)) -> tuple[FakeEntryStore, FakeCodeGraphStore]:
    entries = FakeEntryStore()
    store = FakeCodeGraphStore(entries)
    for source in ("git-a", "git-b"):
        if source in visible:
            entries.visibility[source] = SourceAccess()
    return entries, store


def pending_keys(store) -> set[str]:
    """The queue's pending facts: those with no applied decision."""
    return {
        row.fact_key
        for row in store.review_facts(caller=OPERATOR, limit=100)
        if row.pending
    }


def live(store, node_key: str = "fn_list") -> tuple[FactDraft, ...]:
    node = CodeNode(
        source_id="git-a", project_path="org/repo-a", node_key=node_key,
        kind="function", label=node_key, evidence=ev(),
    )
    return store.live_facts_for([node], caller=OPERATOR, limit=50)


# -- the decision's life ---------------------------------------------------------


def test_a_decision_survives_a_rebuild():
    # Covers: FR-COR-01
    # The rebuild re-derives the graph from the maps; the human lens beside
    # the facts is not derived data and is never touched by it.
    entries, store = seeded()
    f = fact()
    store.upsert_facts([f])
    store.store_decision(decision(f, DecisionAction.ACCEPT))

    store.rebuild_all()

    rows = store.review_facts(caller=OPERATOR, limit=50)
    assert len(rows) == 1
    assert rows[0].decision is not None
    assert rows[0].decision.action is DecisionAction.ACCEPT


def test_an_accept_makes_an_inferred_fact_live():
    # Covers: FR-COR-04
    entries, store = seeded()
    f = fact()
    store.upsert_facts([f])
    assert live(store) == ()  # unjudged: still waiting in the queue

    store.store_decision(decision(f, DecisionAction.ACCEPT))

    assert len(live(store)) == 1
    assert pending_keys(store) == set()  # judged: no longer pending


def test_a_reject_excludes_the_fact_from_answers_but_keeps_the_row():
    # Covers: FR-COR-04
    # Nothing a reject stores is destroyed: the row stays on disk, excluded
    # from answers, the decision recorded beside it.
    entries, store = seeded()
    f = fact()
    store.upsert_facts([f])

    store.store_decision(decision(f, DecisionAction.REJECT))

    assert live(store) == ()  # excluded from answers
    assert store.get_fact(f.key) is not None  # the row is intact
    rows = store.review_facts(caller=OPERATOR, limit=50)
    assert len(rows) == 1 and rows[0].decision.action is DecisionAction.REJECT


def test_a_rejected_fact_stays_rejected_across_reinference_at_the_same_evidence():
    # Covers: FR-COR-01
    # Regeneration at the same evidence version keeps the decision: the human
    # judged this exact claim, and a re-inference that reproduces it changed
    # nothing about what was judged.
    entries, store = seeded()
    f = fact()
    store.upsert_facts([f])
    store.store_decision(decision(f, DecisionAction.REJECT))

    store.upsert_facts([f])  # the same claim, the same evidence

    assert live(store) == ()
    rows = store.review_facts(caller=OPERATOR, limit=50)
    assert rows[0].decision.action is DecisionAction.REJECT


def test_a_correction_keeps_the_operators_words_beside_the_fact():
    # Covers: FR-COR-01
    entries, store = seeded()
    f = fact()
    store.upsert_facts([f])

    store.store_decision(
        decision(f, DecisionAction.CORRECT, correction="it redirects, not relays")
    )

    rows = store.review_facts(caller=OPERATOR, limit=50)
    assert rows[0].decision.correction == "it redirects, not relays"


# -- pending is the absence of an applied decision --------------------------------


def test_pending_is_the_absence_of_an_applied_decision():
    # Covers: FR-COR-04
    # The whole lifecycle, one fact: pending, judged, evidence moves, pending
    # again -- with no state anywhere but the presence of an applying decision.
    entries, store = seeded()
    f = fact()
    store.upsert_facts([f])
    assert pending_keys(store) == {f.key}

    store.store_decision(decision(f, DecisionAction.REJECT))
    assert pending_keys(store) == set()

    moved = fact(blob="c" * 40)  # the evidence file changed
    report = store.upsert_facts([moved])
    assert report.decisions_cleared == 1  # cleared eagerly, at index time
    assert pending_keys(store) == {moved.key}  # and pending again


def test_a_decision_on_moved_evidence_reads_as_none():
    # Covers: FR-COR-04
    # The read guard: even a decision row stored against an older evidence
    # version never applies -- the fact reads as pending, and an inferred
    # fact without an applying decision is not live.
    entries, store = seeded()
    f = fact()  # evidence_at "b"*40; the key is the claim, blob aside
    store.facts[f.key] = f
    store.store_decision(decision(f, DecisionAction.ACCEPT))

    # The row's evidence moves under the decision (bypassing upsert, so the
    # eager clear does not run): the read guard is what must hold.
    store.facts[f.key] = fact(blob="c" * 40)

    rows = store.review_facts(caller=OPERATOR, limit=50)
    assert len(rows) == 1
    assert rows[0].decision is None
    assert live(store) == ()  # inferred, no applying decision: not live


def test_moving_the_evidence_never_leaves_a_stale_decision_applying():
    # Covers: FR-FCT-04, FR-COR-04
    # SC-006: a code change touching a fact's evidence clears its decision;
    # an old decision never masks a new evidence version.
    entries, store = seeded()
    old = fact(blob="b" * 40)
    store.upsert_facts([old])
    store.store_decision(decision(old, DecisionAction.ACCEPT))
    assert len(live(store)) == 1  # accepted: live

    moved = fact(blob="c" * 40)
    store.upsert_facts([moved])

    assert live(store) == ()  # the new version is judged on its own
    assert store.decisions == {}  # the old decision is gone, not masked


# -- visibility -------------------------------------------------------------------


def test_a_fact_is_visible_only_when_every_repository_it_names_is():
    # Covers: FR-ANS-04
    # The fail-closed rule, extended: a fact naming two repositories reads as
    # not there to a caller who can see only one -- in the queue and in
    # answers alike.
    entries, store = seeded(visible=("git-a",))
    cross = fact(repos=("git-a", "git-b"))
    store.upsert_facts([cross])

    assert store.review_facts(caller=Caller.anonymous(), limit=50) == ()
    assert live(store) == ()

    entries.visibility["git-b"] = SourceAccess()  # now both are visible
    assert len(store.review_facts(caller=Caller.anonymous(), limit=50)) == 1


def test_the_fake_satisfies_the_store_port():
    # Covers: FR-COR-01
    entries, store = seeded()
    assert isinstance(store, CodeGraphStore)
