"""The impact walk (specs/010-cross-repo-facts, US2).

The question -- "what breaks if I change this?" -- answered as a bounded
transitive walk over the code layer alone: no facts, no model, no review
loop. These tests prove the walk's contract: direct consumers first and
transitive ones after, cycles that terminate, caps that bound the climb and
get reported, grouping per project with the catalog's owning team, and
visibility at every hop -- an invisible row reads not there, never denied.
"""

from __future__ import annotations

import pytest

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.use_cases.impact import MAX_DEPTH, MAX_RESULTS, ImpactWalk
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
        kind=kind, label=label if label is not None else f"{key}()",
        evidence=ev(),
    )


def ce(consumer: CodeNode, target: CodeNode, relation: str = "call") -> CodeEdge:
    """An edge climbing from the consumer into the target: the walk reads
    edges whose `to` end is a visited node."""
    return CodeEdge(
        source_id=consumer.source_id, project_path=consumer.project_path,
        relation=relation, from_key=consumer.node_key,
        to_source_id=target.source_id, to_project_path=target.project_path,
        to_key=target.node_key, confidence=Confidence.EXTRACTED, evidence=ev(),
    )


def seeded(*nodes: CodeNode, edges=()) -> tuple[FakeEntryStore, FakeCodeGraphStore]:
    entries = FakeEntryStore()
    store = FakeCodeGraphStore(entries)
    store.nodes.extend(nodes)
    store.edges.extend(edges)
    # Every source with a row gets an unrestricted access row, standing in
    # for the scheduler having recorded it; a test that restricts one does
    # so afterwards.
    for n in nodes:
        entries.visibility.setdefault(n.source_id, SourceAccess())
    return entries, store


def walk(entries, store) -> ImpactWalk:
    return ImpactWalk(store, entries=entries)


def chain(length: int) -> tuple[list[CodeNode], list[CodeEdge]]:
    """A chain target <- c1 <- c2 <- ... <- c<length>, one project each."""
    target = cn("p0", "org/target", "endpoint", kind="endpoint", label="/v1/things")
    nodes = [target]
    edges = []
    previous = target
    for i in range(1, length + 1):
        consumer = cn(f"p{i}", f"org/s{i}", f"fn_{i}")
        nodes.append(consumer)
        edges.append(ce(consumer, previous))
        previous = consumer
    return nodes, edges


# -- the walk itself --------------------------------------------------------------


def test_direct_consumers_come_first_and_transitive_ones_follow():
    # Covers: FR-ANS-01
    nodes, edges = chain(2)
    entries, store = seeded(*nodes, edges=edges)

    result = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())

    assert result.status == "ok"
    assert [n.node_key for n in result.targets] == ["endpoint"]
    hops = [(h.node.node_key, h.level) for h in result.hops]
    assert hops == [("fn_1", 1), ("fn_2", 2)]
    assert [h.direct for h in result.hops] == [True, False]
    # Every hop carries the connecting edge's evidence and relation.
    assert result.hops[0].relation == "call"
    assert result.hops[0].evidence == ev()


def test_a_cycle_terminates_instead_of_climbing_forever():
    # Covers: FR-ANS-05
    # A consumes B, B consumes A: the walk from A finds B, then A is already
    # visited -- the climb stops, the cycle never repeats.
    a = cn("p-a", "org/a", "endpoint", kind="endpoint")
    b = cn("p-b", "org/b", "fn_b")
    entries, store = seeded(a, b, edges=[ce(b, a), ce(a, b)])

    result = walk(entries, store).execute("endpoint", caller=Caller.anonymous())

    assert [h.node.node_key for h in result.hops] == ["fn_b"]
    assert result.truncated is False


def test_the_depth_cap_bounds_the_climb_and_gets_reported():
    # Covers: FR-ANS-05, FR-ANS-01
    nodes, edges = chain(MAX_DEPTH + 2)
    entries, store = seeded(*nodes, edges=edges)

    result = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())

    assert len(result.hops) == MAX_DEPTH
    assert result.truncated is True
    assert result.depth_cap == MAX_DEPTH

    # The caller's own depth may only lower the cap.
    shallow = walk(entries, store).execute(
        "/v1/things", caller=Caller.anonymous(), depth=2
    )
    assert len(shallow.hops) == 2
    assert shallow.depth_cap == 2

    greedy = walk(entries, store).execute(
        "/v1/things", caller=Caller.anonymous(), depth=99
    )
    assert greedy.depth_cap == MAX_DEPTH


def test_the_result_cap_bounds_the_walk_and_gets_reported():
    # Covers: FR-ANS-05
    target = cn("p0", "org/target", "endpoint", kind="endpoint")
    many = [cn(f"p{i}", f"org/s{i}", f"fn_{i}") for i in range(1, MAX_RESULTS + 51)]
    entries, store = seeded(
        target, *many, edges=[ce(consumer, target) for consumer in many]
    )

    result = walk(entries, store).execute("endpoint", caller=Caller.anonymous())

    assert len(result.hops) == MAX_RESULTS
    assert result.truncated is True
    assert result.result_cap == MAX_RESULTS

    limited = walk(entries, store).execute(
        "endpoint", caller=Caller.anonymous(), limit=50
    )
    assert len(limited.hops) == 50
    assert limited.result_cap == 50


def test_a_walk_that_ends_naturally_is_not_truncated():
    # Covers: FR-ANS-05
    nodes, edges = chain(2)
    entries, store = seeded(*nodes, edges=edges)
    result = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())
    assert result.truncated is False
    assert (result.depth_cap, result.result_cap) == (MAX_DEPTH, MAX_RESULTS)


# -- grouping and the catalog's team ----------------------------------------------


def system_entry(source: str, project: str, *, team: str | None = None) -> Entry:
    return Entry(
        id=entry_id_for(source, project),
        type=EntryType.SYSTEM,
        title={"en": project},
        location=Location(kind="gitlab", ref={"project": project}, url=f"https://git/{project}"),
        source_id=source,
        owner_team=team,
    )


def test_results_group_per_project_with_the_system_entry_and_its_team():
    # Covers: FR-ANS-02 (grouping and the team from catalog data; the
    # conditions half is the next test)
    target = cn("open", "org/a", "endpoint", kind="endpoint", label="/v1/things")
    consumer_a = cn("open", "org/a", "handler")
    consumer_b = cn("closed", "org/b", "fn_b")
    entries, store = seeded(
        target, consumer_a, consumer_b,
        edges=[ce(consumer_a, target), ce(consumer_b, target)],
    )
    entries.upsert(system_entry("open", "org/a", team="platform"))
    entries.upsert(system_entry("closed", "org/b"))  # no team in the catalog

    result = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())

    groups = {(g.source_id, g.project_path): g for g in result.projects}
    assert set(groups) == {("open", "org/a"), ("closed", "org/b")}
    open_group = groups[("open", "org/a")]
    assert open_group.system_entry_id == entry_id_for("open", "org/a")
    assert open_group.owner_team == "platform"
    assert [h.node.node_key for h in open_group.hops] == ["handler"]
    # A project the catalog holds no team for simply has none -- not an error.
    assert groups[("closed", "org/b")].owner_team is None
    # The conditions field exists from day one and is empty until facts do.
    assert result.conditions == ()


def test_stored_conditions_surface_along_the_walk():
    # Covers: FR-ANS-02
    # A live fact's conditions ride with the walked node they attach to: the
    # answer says where the condition lives, not just that one exists.
    target = cn("open", "org/open", "endpoint", kind="endpoint", label="/v1/things")
    handler = cn("open", "org/open", "handler")
    entries, store = seeded(
        target, handler, edges=[ce(handler, target)]
    )
    store.upsert_facts(
        [
            FactDraft(
                kind="serves", subject="handler", object="/v1/things",
                grade=ContractGrade.EXPLICIT, confidence=1.0, repos=("open",),
                evidence=ev(), evidence_at="c" * 40,
                conditions=("only in the EU region", "rate-limited to 100/s"),
            )
        ]
    )

    result = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())

    assert [(c.node_key, c.kind, c.conditions) for c in result.conditions] == [
        ("handler", "serves", ("only in the EU region", "rate-limited to 100/s"))
    ]
    # The payload carries them too -- the tool's answer, not just the model.
    payload = result.tool_payload()
    assert payload["conditions"] == [
        {
            "node_key": "handler", "kind": "serves", "subject": "handler",
            "object": "/v1/things",
            "conditions": ["only in the EU region", "rate-limited to 100/s"],
        }
    ]


def test_an_unjudged_inferred_fact_surfaces_no_conditions():
    # Covers: FR-ANS-02, FR-FCT-02
    # A doubtful fact is still waiting in the review queue: it is not live,
    # so its conditions never reach an answer.
    target = cn("open", "org/open", "endpoint", kind="endpoint", label="/v1/things")
    handler = cn("open", "org/open", "handler")
    entries, store = seeded(
        target, handler, edges=[ce(handler, target)]
    )
    store.upsert_facts(
        [
            FactDraft(
                kind="serves", subject="handler", object="/v1/things",
                grade=ContractGrade.INFERRED, confidence=0.4, repos=("open",),
                evidence=ev(), evidence_at="c" * 40,
                conditions=("maybe",),
            )
        ]
    )

    result = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())

    assert result.conditions == ()


# -- visibility at every hop -------------------------------------------------------


def hidden_entries_and_store() -> tuple[FakeEntryStore, FakeCodeGraphStore]:
    target = cn("open", "org/open", "endpoint", kind="endpoint", label="/v1/things")
    visible = cn("open", "org/open", "handler")
    hidden = cn("secret", "org/secret", "fn_hidden")
    entries, store = seeded(
        target, visible, hidden,
        edges=[ce(visible, target), ce(hidden, target)],
    )
    entries.visibility["open"] = SourceAccess()
    entries.visibility["secret"] = SourceAccess(groups=["eng"])
    return entries, store


def test_an_invisible_consumer_never_appears():
    # Covers: FR-ANS-04
    # The hidden repo's consumer reads not there for the anonymous caller --
    # and the answer gives no hint that it exists (SC-003).
    entries, store = hidden_entries_and_store()

    anonymous = walk(entries, store).execute("/v1/things", caller=Caller.anonymous())
    assert [h.node.node_key for h in anonymous.hops] == ["handler"]

    member = walk(entries, store).execute(
        "/v1/things", caller=Caller.in_groups(["eng"])
    )
    assert {h.node.node_key for h in member.hops} == {"handler", "fn_hidden"}


def test_an_invisible_target_reads_exactly_as_a_nonexistent_one():
    # Covers: FR-ANS-04
    # A target the caller cannot see must not reveal itself: the answer shape
    # is identical to a query that matched nothing at all.
    entries, store = hidden_entries_and_store()
    entries.upsert(system_entry("secret", "org/secret"))

    invisible = walk(entries, store).execute(
        "fn_hidden", caller=Caller.anonymous()
    )
    nonexistent = walk(entries, store).execute(
        "no-such-node-anywhere", caller=Caller.anonymous()
    )

    assert invisible.status == "not_found"
    assert invisible.tool_payload() == nonexistent.tool_payload()


def test_a_query_that_matches_nothing_reads_not_found():
    entries, store = seeded(cn("open", "org/a", "f"))
    result = walk(entries, store).execute("no-such-node", caller=Caller.anonymous())
    assert result.status == "not_found"
    assert result.hops == () and result.targets == () and result.projects == ()


# -- the layering the guarantee rests on -------------------------------------------


def test_the_walk_depends_on_the_port_alone():
    # Covers: NFR-CRF-01, NFR-CRF-03
    # The use case takes ports and names no database; tests/test_boundaries.py
    # enforces the import rule, and this pins the runtime shape: the
    # in-memory fake satisfies the port the real store does. No model and no
    # clock enters the constructor -- the answer is assembled from stored
    # data alone, so a down model endpoint changes nothing it serves.
    entries, store = seeded(cn("open", "org/a", "f"))
    assert isinstance(store, CodeGraphStore)
    result = walk(entries, store).execute("no-such-node", caller=Caller.anonymous())
    assert result.status == "not_found"
