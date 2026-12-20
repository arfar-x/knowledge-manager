"""The relation question through a read-only door: compact context, both-
endpoints visibility, bounded results (FR-REL-06, FR-CHK-03, FR-CHK-06,
NFR-GRP-06)."""

from __future__ import annotations

from datetime import datetime, timezone

from kb.application.use_cases.related_context import EXCERPT_CHARS, MAX_LIMIT, RelatedContext
from kb.domain.entry import Entry, EntryType, Location, fetch_hint_for
from kb.domain.graph import Chunk, Edge
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeEntryStore, FakeGraphStore

GATEWAY = Entry(
    id="confluence-eng:10",
    type=EntryType.DOC,
    title={"en": "Payments gateway"},
    location=Location(kind="confluence", ref={"page_id": "10"}, url="https://wiki/10"),
    source_id="confluence-eng",
)
REFUNDS = Entry(
    id="confluence-eng:11",
    type=EntryType.DOC,
    title={"en": "Refund retries"},
    location=Location(kind="confluence", ref={"page_id": "11"}, url="https://wiki/11"),
    source_id="confluence-eng",
)
TICKET = Entry(
    id="jira-eng:PROJX-1",
    type=EntryType.DOC,
    title={"en": "PROJX-1 Set up the gateway"},
    location=Location(kind="jira", ref={"issue_key": "PROJX-1"}, url="https://jira/PROJX-1"),
    source_id="jira-eng",
)

DEPENDS = Edge(
    kind="depends_on",
    subject_entry_id=GATEWAY.id,
    object_entry_id=REFUNDS.id,
    prov_entry_id=GATEWAY.id,
    prov_position=1,
)


def wired(*, edges=(DEPENDS,), chunks=None):
    store = FakeEntryStore()
    for entry in (GATEWAY, REFUNDS, TICKET):
        store.upsert(entry)
    graph = FakeGraphStore(store)
    graph.put_edges(GATEWAY.id, edges)
    if chunks:
        graph.put_chunks(GATEWAY.id, chunks)
    return store, graph, RelatedContext(store, graph)


CHUNKS = tuple(
    Chunk(entry_id=GATEWAY.id, position=n, text=f"Excerpt number {n} of the gateway page.")
    for n in (1, 2, 3)
)


def test_a_relation_comes_back_as_compact_context_with_a_catalog_link():
    # Covers: FR-CHK-03, FR-REL-06
    _, _, related = wired()
    result = related.execute(GATEWAY.id, caller=Caller.operator_tool())
    assert result is not None
    assert result.entry["id"] == GATEWAY.id
    (neighbor,) = result.neighbors
    assert neighbor.kind == "depends_on"
    assert neighbor.direction == "out"
    assert neighbor.other["id"] == REFUNDS.id
    assert neighbor.other["fetch"] == fetch_hint_for(
        REFUNDS.id, REFUNDS.location, has_content=False
    )
    # Provenance: the entry whose text made the claim, and the position.
    assert neighbor.prov_entry_id == GATEWAY.id
    assert neighbor.prov_position == 1


def test_the_excerpt_is_the_claim_in_its_own_words_not_a_summary():
    # Covers: FR-CHK-03
    _, _, related = wired(chunks=CHUNKS)
    result = related.execute(GATEWAY.id, caller=Caller.operator_tool())
    (neighbor,) = result.neighbors
    assert neighbor.prov_excerpt == CHUNKS[0].text
    # The queried entry's own excerpts travel with it, positioned.
    assert [c["position"] for c in result.chunks] == [1, 2, 3]
    assert all(len(c["text"]) < len("x" * 10_000) for c in result.chunks)


def test_a_long_claim_excerpt_is_cut_at_a_word_boundary():
    # Covers: FR-REL-12
    # A 300-character claim context would cost more than the claim itself;
    # the served excerpt is bounded, the stored chunk is not.
    long_text = ("word " * 60).strip()
    _, _, related = wired(chunks=(Chunk(entry_id=GATEWAY.id, position=1, text=long_text),))
    result = related.execute(GATEWAY.id, caller=Caller.operator_tool())
    (neighbor,) = result.neighbors
    excerpt = neighbor.prov_excerpt
    assert excerpt is not None
    assert len(excerpt) <= EXCERPT_CHARS + 1, "the cut plus the ellipsis mark"
    assert excerpt.endswith("…"), "the cut is visible, not silent"
    stem = excerpt.rstrip("…")
    assert long_text.startswith(stem)
    assert long_text[len(stem)] == " ", "the cut lands on a word boundary"


def test_neighbours_page_through_without_gaps_or_duplicates():
    # Covers: FR-REL-13
    # Five neighbours, pages of two: walking next_offset reproduces the full
    # list in the store's one order, and the last page says so by being null.
    store = FakeEntryStore()
    store.upsert(GATEWAY)
    edges = []
    for n in range(2, 7):
        other = Entry(
            id=f"jira-eng:PROJX-{n}",
            type=EntryType.DOC,
            title={"en": f"Issue {n}"},
            location=Location(kind="jira", ref={"issue_key": f"PROJX-{n}"}, url=f"https://jira/{n}"),
            source_id="jira-eng",
        )
        store.upsert(other)
        edges.append(
            Edge(
                kind="depends_on",
                subject_entry_id=GATEWAY.id,
                object_entry_id=other.id,
                prov_entry_id=GATEWAY.id,
                prov_position=1,
            )
        )
    graph = FakeGraphStore(store)
    graph.put_edges(GATEWAY.id, edges)
    related = RelatedContext(store, graph)
    caller = Caller.operator_tool()

    seen: list[str] = []
    offset = None
    for _ in range(10):  # bounded walk: a cycle hangs this test, not a runner
        page = related.execute(GATEWAY.id, limit=2, offset=offset, caller=caller)
        seen.extend(neighbor.other["id"] for neighbor in page.neighbors)
        offset = page.next_offset
        if offset is None:
            break
    assert seen == [f"jira-eng:PROJX-{n}" for n in range(2, 7)]  # store order: by object id
    # A negative offset reads from the start, not an error.
    first = related.execute(GATEWAY.id, limit=2, caller=caller)
    assert related.execute(GATEWAY.id, limit=2, offset=-3, caller=caller).neighbors == first.neighbors
    # Past the end: an empty page with no next.
    past = related.execute(GATEWAY.id, limit=2, offset=99, caller=caller)
    assert past.neighbors == () and past.next_offset is None


def test_an_edge_is_served_only_when_both_endpoints_are_visible():
    # Covers: FR-REL-06, FR-CHK-06
    # One invisible endpoint hides the whole edge, from both sides: neither
    # the relation nor its target is revealed.
    store, _, related = wired()
    store.apply_visibility(
        {
            "confluence-eng": SourceAccess(),
            "jira-eng": SourceAccess(groups={"eng"}),
        },
        at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    # The edge here is between two confluence-eng entries, so an
    # unrestricted caller sees it; restrict that source and it vanishes.
    assert related.execute(GATEWAY.id, caller=Caller.anonymous()) is not None
    store.visibility["confluence-eng"] = SourceAccess(groups={"eng"})
    assert related.execute(GATEWAY.id, caller=Caller.anonymous()) is None  # not found
    member = Caller.in_groups(["eng"])
    assert related.execute(GATEWAY.id, caller=member) is not None


def test_an_invisible_endpoint_hides_the_edge_from_the_other_side_too():
    # Covers: FR-REL-06, FR-CHK-06
    # The edge crosses sources: gateway (confluence-eng) depends on a ticket
    # (jira-eng). Hide jira-eng and the edge is gone for everyone but the
    # operator -- asked from either endpoint.
    cross = Edge(
        kind="depends_on",
        subject_entry_id=GATEWAY.id,
        object_entry_id=TICKET.id,
        prov_entry_id=GATEWAY.id,
    )
    store, _, related = wired(edges=(cross,))
    store.apply_visibility(
        {
            "confluence-eng": SourceAccess(),
            "jira-eng": SourceAccess(groups={"eng"}),
        },
        at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    anonymous = Caller.anonymous()
    from_gateway = related.execute(GATEWAY.id, caller=anonymous)
    assert from_gateway.neighbors == ()  # edge hidden, not denied
    assert from_gateway.entry["id"] == GATEWAY.id  # …the entry itself is visible
    from_ticket = related.execute(TICKET.id, caller=anonymous)
    assert from_ticket is None  # the ticket's source is hidden: not found


def test_an_operator_sees_edges_the_restricted_donot():
    # Covers: FR-REL-06
    cross = Edge(
        kind="depends_on",
        subject_entry_id=GATEWAY.id,
        object_entry_id=TICKET.id,
        prov_entry_id=GATEWAY.id,
    )
    store, _, related = wired(edges=(cross,))
    store.apply_visibility(
        {"confluence-eng": SourceAccess(), "jira-eng": SourceAccess(groups={"eng"})},
        at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    operator = related.execute(GATEWAY.id, caller=Caller.operator_tool())
    assert len(operator.neighbors) == 1
    assert operator.neighbors[0].other["id"] == TICKET.id


def test_a_nonexistent_entry_reads_as_not_found():
    # Covers: FR-REL-06
    _, _, related = wired()
    assert related.execute("nowhere:1", caller=Caller.operator_tool()) is None


def test_kinds_filter_and_the_limit_bound_the_answer():
    # Covers: NFR-GRP-06
    # A dense hub must not stall the question: the cap holds whatever is
    # asked for.
    # The fake store replaces by provenance entry like the table does, so
    # one provenance entry with distinct positions builds a dense hub.
    dense = tuple(
        Edge(
            kind="depends_on",
            subject_entry_id=GATEWAY.id,
            object_entry_id=REFUNDS.id,
            prov_entry_id=TICKET.id,
            prov_position=n,
        )
        for n in range(1, MAX_LIMIT + 11)
    )
    store, graph, related = wired(edges=dense)
    result = related.execute(GATEWAY.id, limit=10_000, caller=Caller.operator_tool())
    assert len(result.neighbors) == MAX_LIMIT  # the ask was clamped, not honoured

    filtered = related.execute(
        GATEWAY.id, kinds=["owned_by"], caller=Caller.operator_tool()
    )
    assert filtered.neighbors == ()  # nothing of that kind exists