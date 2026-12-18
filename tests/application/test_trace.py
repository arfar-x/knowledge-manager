"""The event trace (specs/010-cross-repo-facts, US4).

The question -- "what happens when X?" -- answered by deterministic assembly
over facts, code-graph edges and the catalog's own records: no model at
question time (FR-ANS-03). These tests prove the trace's contract: an ordered
path with the relation and evidence of every hop, the owning project's team
attached, live facts riding the hops they touch, direction both ways, a cycle
that terminates, and visibility at every hop -- a chain crossing a boundary
reads as ended, and the invisible remainder never appears (FR-ANS-04).
"""

from __future__ import annotations

import pytest

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.use_cases.trace import MAX_DEPTH, TraceWalk
from kb.domain.code_graph import (
    CodeEdge,
    CodeNode,
    Confidence,
    ContractGrade,
    Evidence,
    FactDraft,
)
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.identity import entry_id_for
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeCodeGraphStore, FakeEntryStore


def ev(file: str = "f.py", line: int = 1) -> Evidence:
    return Evidence(file=file, line=line, blob="b" * 40)


def cn(
    source: str, project: str, key: str, kind: str = "function",
    label: str | None = None,
) -> CodeNode:
    return CodeNode(
        source_id=source, project_path=project, node_key=key,
        kind=kind, label=label if label is not None else key,
        evidence=ev(),
    )


def edge(frm: CodeNode, to: CodeNode, relation: str, evidence: Evidence | None = None) -> CodeEdge:
    """An edge pointing the way the flow goes: the downstream trace climbs
    along `from -> to`, the upstream trace against it."""
    return CodeEdge(
        source_id=frm.source_id, project_path=frm.project_path,
        relation=relation, from_key=frm.node_key,
        to_source_id=to.source_id, to_project_path=to.project_path,
        to_key=to.node_key, confidence=Confidence.EXTRACTED,
        evidence=evidence or ev(),
    )


def system_entry(source: str, project: str, *, team: str | None = None) -> Entry:
    return Entry(
        id=entry_id_for(source, project),
        type=EntryType.SYSTEM,
        title={"en": project},
        location=Location(kind="gitlab", ref={"project": project}, url=f"https://git/{project}"),
        source_id=source,
        owner_team=team,
    )


def event_chain() -> tuple[list[CodeNode], list[CodeEdge]]:
    """The T036 scenario: an event raised in one team's service, relayed via
    a topic into another team's backend, produced onward.

    publish_order --emits--> order.created --relays--> orders
        --delivers--> on_order --emits--> order.settled
    """
    publisher = cn("svc-a", "org/a", "publish_order", label="publishOrder()")
    created = cn("svc-a", "org/a", "order.created", kind="event", label="order.created")
    topic = cn("svc-b", "org/b", "orders", kind="topic", label="orders")
    consumer = cn("svc-b", "org/b", "on_order", label="onOrder()")
    settled = cn("svc-b", "org/b", "order.settled", kind="event", label="order.settled")
    edges = [
        edge(publisher, created, "emits", ev("publisher.py", 3)),
        edge(created, topic, "relays", ev("relay.py", 8)),
        edge(topic, consumer, "delivers", ev("consumer.py", 14)),
        edge(consumer, settled, "emits", ev("producer.py", 21)),
    ]
    return [publisher, created, topic, consumer, settled], edges


def seeded(*nodes: CodeNode, edges=()):
    entries = FakeEntryStore()
    store = FakeCodeGraphStore(entries)
    store.nodes.extend(nodes)
    store.edges.extend(edges)
    for n in nodes:
        entries.visibility.setdefault(n.source_id, SourceAccess())
    return entries, store


def trace_chain(teams: dict[str, str | None] | None = None):
    nodes, edges = event_chain()
    # The team of each project, via the catalog's system entries.
    entries = FakeEntryStore()
    store = FakeCodeGraphStore(entries)
    store.nodes.extend(nodes)
    store.edges.extend(edges)
    for n in nodes:
        entries.visibility.setdefault(n.source_id, SourceAccess())
    entries.upsert(system_entry("svc-a", "org/a", team=(teams or {}).get("svc-a")))
    entries.upsert(system_entry("svc-b", "org/b", team=(teams or {}).get("svc-b")))
    return entries, store


# -- the path itself ---------------------------------------------------------------


def test_a_downstream_trace_returns_the_ordered_path_with_evidence_and_teams():
    # Covers: FR-ANS-03
    entries, store = trace_chain(teams={"svc-a": "platform", "svc-b": "payments"})

    result = TraceWalk(store, entries=entries).execute(
        "order.created", caller=Caller.anonymous()
    )

    assert result.status == "ok"
    assert result.start is not None and result.start.node_key == "order.created"
    assert result.start_team == "platform"
    assert [(h.node.node_key, h.level) for h in result.hops] == [
        ("orders", 1), ("on_order", 2), ("order.settled", 3),
    ]
    # Every hop carries the connecting edge's relation and evidence.
    assert [h.relation for h in result.hops] == ["relays", "delivers", "emits"]
    assert [h.evidence.file for h in result.hops] == ["relay.py", "consumer.py", "producer.py"]
    # The owning project's team, from the catalog's own record.
    assert [h.owner_team for h in result.hops] == ["payments", "payments", "payments"]
    assert result.truncated is False


def test_an_upstream_trace_climbs_against_the_flow_to_the_producer():
    # Covers: FR-ANS-03
    entries, store = trace_chain()

    result = TraceWalk(store, entries=entries).execute(
        "orders", caller=Caller.anonymous(), direction="upstream"
    )

    assert [(h.node.node_key, h.relation) for h in result.hops] == [
        ("order.created", "relays"), ("publish_order", "emits"),
    ]


def test_the_answer_is_deterministic_assembly_with_no_model_at_question_time():
    # Covers: FR-ANS-03, NFR-CRF-01
    # The use case depends on the two ports and nothing else -- no clock, no
    # summarizer, no pipeline: a down model endpoint changes nothing it serves,
    # and the same stored graph always assembles the same answer.
    entries, store = trace_chain()
    walk = TraceWalk(store, entries=entries)
    assert isinstance(store, CodeGraphStore)

    first = walk.execute("order.created", caller=Caller.anonymous()).tool_payload()
    second = walk.execute("order.created", caller=Caller.anonymous()).tool_payload()
    assert first == second


def test_a_cycle_terminates_instead_of_climbing_forever():
    # Covers: FR-ANS-05
    a = cn("p-a", "org/a", "evt_a", kind="event")
    b = cn("p-b", "org/b", "evt_b", kind="event")
    entries, store = seeded(a, b, edges=[edge(a, b, "relays"), edge(b, a, "relays")])

    result = TraceWalk(store, entries=entries).execute("evt_a", caller=Caller.anonymous())

    assert [h.node.node_key for h in result.hops] == ["evt_b"]
    assert result.truncated is False


def test_the_depth_cap_bounds_the_climb_and_gets_reported():
    # Covers: FR-ANS-05
    # A long relay chain: the cap stops the climb and says so.
    nodes: list[CodeNode] = []
    edges: list[CodeEdge] = []
    previous = cn("p0", "org/p0", "start", kind="event")
    nodes.append(previous)
    for i in range(MAX_DEPTH + 3):
        nxt = cn(f"p{i + 1}", f"org/p{i + 1}", f"hop_{i}", kind="event")
        nodes.append(nxt)
        edges.append(edge(previous, nxt, "relays"))
        previous = nxt
    entries, store = seeded(*nodes, edges=edges)

    result = TraceWalk(store, entries=entries).execute("start", caller=Caller.anonymous())

    assert len(result.hops) == MAX_DEPTH
    assert result.truncated is True
    assert result.depth_cap == MAX_DEPTH


# -- facts ride the hops they touch -------------------------------------------------


def test_live_facts_attach_to_the_hops_they_touch():
    # Covers: FR-ANS-03
    # An explicit fact with conditions rides the hop it names; an unjudged
    # inferred fact is still waiting in the queue, so it never rides (FR-FCT-02).
    entries, store = trace_chain()
    store.upsert_facts(
        [
            FactDraft(
                kind="serves", subject="orders", object="on_order",
                grade=ContractGrade.EXPLICIT, confidence=1.0, repos=("svc-b",),
                evidence=ev(), evidence_at="c" * 40,
                conditions=("only in the EU region",),
            ),
            FactDraft(
                # A different claim: a fact key is (kind, subject, object),
                # so the unjudged one stands beside the explicit one instead
                # of replacing it.
                kind="serves", subject="on_order", object="order.settled",
                grade=ContractGrade.INFERRED, confidence=0.4, repos=("svc-b",),
                evidence=ev(), evidence_at="c" * 40,
                conditions=("maybe",),
            ),
        ]
    )

    result = TraceWalk(store, entries=entries).execute(
        "order.created", caller=Caller.anonymous()
    )

    hops = {h.node.node_key: h for h in result.hops}
    # The fact names both endpoints, so it rides both hops.
    assert [f.conditions for f in hops["orders"].facts] == [("only in the EU region",)]
    assert [f.conditions for f in hops["on_order"].facts] == [("only in the EU region",)]
    # Nothing names the last hop except the unjudged fact -- not live, so
    # it never rides.
    assert hops["order.settled"].facts == ()


# -- visibility at every hop ---------------------------------------------------------


def hidden_chain() -> tuple[FakeEntryStore, FakeCodeGraphStore]:
    """The same flow, but the consumer's project is hidden from anonymous."""
    nodes, edges = event_chain()
    entries = FakeEntryStore()
    store = FakeCodeGraphStore(entries)
    # Move the consumer onward into a hidden project.
    store.nodes = [
        cn("svc-a", "org/a", "publish_order", label="publishOrder()"),
        cn("svc-a", "org/a", "order.created", kind="event", label="order.created"),
        cn("svc-b", "org/b", "orders", kind="topic", label="orders"),
        cn("secret", "org/secret", "on_order", label="onOrder()"),
        cn("secret", "org/secret", "order.settled", kind="event", label="order.settled"),
    ]
    store.edges = [
        edge(store.nodes[0], store.nodes[1], "emits"),
        edge(store.nodes[1], store.nodes[2], "relays"),
        edge(store.nodes[2], store.nodes[3], "delivers"),
        edge(store.nodes[3], store.nodes[4], "emits"),
    ]
    entries.visibility["svc-a"] = SourceAccess()
    entries.visibility["svc-b"] = SourceAccess()
    entries.visibility["secret"] = SourceAccess(groups=["eng"])
    return entries, store


def test_a_chain_stopping_at_a_visibility_boundary_reads_as_ended():
    # Covers: FR-ANS-04, FR-ANS-03
    entries, store = hidden_chain()

    anonymous = TraceWalk(store, entries=entries).execute(
        "order.created", caller=Caller.anonymous()
    )
    # The trace stops at the topic: the invisible remainder never appears,
    # and nothing says it exists.
    assert [h.node.node_key for h in anonymous.hops] == ["orders"]

    member = TraceWalk(store, entries=entries).execute(
        "order.created", caller=Caller.in_groups(["eng"])
    )
    assert [h.node.node_key for h in member.hops] == ["orders", "on_order", "order.settled"]


def test_an_invisible_start_reads_exactly_as_a_nonexistent_one():
    # Covers: FR-ANS-04
    entries, store = hidden_chain()

    invisible = TraceWalk(store, entries=entries).execute(
        "on_order", caller=Caller.anonymous()
    )
    nonexistent = TraceWalk(store, entries=entries).execute(
        "no-such-event-anywhere", caller=Caller.anonymous()
    )

    assert invisible.status == "not_found"
    assert invisible.tool_payload() == nonexistent.tool_payload()
    assert "on_order" not in str(invisible.tool_payload())
