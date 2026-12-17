"""The derived graph layer in real Postgres: the SQL-side visibility matrix,
the rebuild, the cache and the caps (specs/009-knowledge-graph).

The unit tests prove the rules with fakes; these prove the adapter honours
them -- visibility inside the query (FR-CHK-06, FR-REL-06), the single-
transaction rebuild (FR-REL-04), the cache round trip (FR-REL-08) and the
deletion cleanup (FR-REL-09).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kb.adapters.outbound.postgres_graph import PostgresGraphStore
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import Chunk, Edge, Extraction
from kb.domain.visibility import Caller, SourceAccess

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)


def entry(source: str, n: int, *, content_hash: str = "h1") -> Entry:
    return Entry(
        id=f"{source}:{n}",
        type=EntryType.DOC,
        title={"en": f"Gateway notes {n}"},
        keywords=("gateway",),
        location=Location(kind="gitlab", ref={"path": f"{n}.md"}, url=f"https://x/{source}/{n}"),
        source_id=source,
        content_hash=content_hash,
        last_seen_at=NOW,
    )


@pytest.fixture()
def graph(store) -> PostgresGraphStore:
    return PostgresGraphStore(store.connection)


def edge(kind: str, subject: str, object_: str, prov: str, pos: int | None = 1) -> Edge:
    return Edge(
        kind=kind,
        subject_entry_id=subject,
        object_entry_id=object_,
        prov_entry_id=prov,
        prov_position=pos,
    )


# -- chunks (FR-CHK-01, FR-CHK-02, FR-CHK-05) ----------------------------------


def test_chunks_round_trip_in_position_order(store, graph):
    # Covers: FR-CHK-05
    store.upsert(entry("open", 1))
    chunks = tuple(
        Chunk(entry_id="open:1", position=n, text=f"Excerpt {n}.") for n in (1, 2, 3)
    )
    graph.put_chunks("open:1", chunks)
    assert graph.chunks_of("open:1", limit=10) == chunks
    # The limit bounds the read.
    assert len(graph.chunks_of("open:1", limit=2)) == 2


def test_rebuilding_chunks_replaces_them_wholesale(store, graph):
    # Covers: FR-CHK-02
    store.upsert(entry("open", 1))
    graph.put_chunks(
        "open:1", (Chunk(entry_id="open:1", position=1, text="old one"),)
    )
    graph.put_chunks(
        "open:1",
        (
            Chunk(entry_id="open:1", position=1, text="new one"),
            Chunk(entry_id="open:1", position=2, text="new two"),
        ),
    )
    assert [c.text for c in graph.chunks_of("open:1", limit=10)] == ["new one", "new two"]
    # An empty write drops them: a document with no usable text has none.
    graph.put_chunks("open:1", ())
    assert graph.chunks_of("open:1", limit=10) == ()


# -- the visibility matrix (FR-CHK-06, FR-REL-06) -------------------------------


@pytest.fixture()
def two_sources(store):
    for n in (1, 2):
        store.upsert(entry("open", n))
        store.upsert(entry("closed", n))
    store.apply_visibility(
        {"open": SourceAccess(), "closed": SourceAccess(groups=["eng"])}, at=NOW
    )
    return store


def test_an_edge_is_served_only_when_both_endpoints_are_visible(two_sources, graph):
    # Covers: FR-REL-06, FR-CHK-06
    # open:1 depends on closed:2. The edge crosses the visibility line, so
    # it exists for the group and the operator -- and for nobody else, from
    # either endpoint.
    graph.put_edges(
        "open:1", (edge("depends_on", "open:1", "closed:2", "open:1"),)
    )
    anonymous = Caller.anonymous()
    operator = Caller.operator_tool()

    assert len(graph.neighbors("open:1", limit=10, caller=operator)) == 1
    assert len(graph.neighbors("closed:2", limit=10, caller=operator)) == 1
    # Neither endpoint alone is enough: the hidden side hides the whole edge.
    assert graph.neighbors("open:1", limit=10, caller=anonymous) == ()
    assert graph.neighbors("closed:2", limit=10, caller=anonymous) == ()
    member = Caller.in_groups(["eng"])
    assert len(graph.neighbors("open:1", limit=10, caller=member)) == 1


def test_a_deleted_endpoint_serves_no_edge_even_between_syncs(two_sources, graph):
    # Covers: FR-REL-09
    graph.put_edges("open:1", (edge("depends_on", "open:1", "closed:2", "open:1"),))
    operator = Caller.operator_tool()
    assert len(graph.neighbors("open:1", limit=10, caller=operator)) == 1

    two_sources.mark_missing({"closed:2"}, at=NOW + timedelta(minutes=1))
    # Soft-deleted, rows still there -- and still not served.
    assert graph.neighbors("open:1", limit=10, caller=operator) == ()
    assert graph.neighbors("closed:2", limit=10, caller=operator) == ()


def test_drop_entry_graph_removes_every_trace(store, graph):
    # Covers: FR-REL-09
    store.upsert(entry("open", 1))
    store.upsert(entry("open", 2))
    graph.put_chunks("open:1", (Chunk(entry_id="open:1", position=1, text="x"),))
    graph.put_edges("open:1", (edge("depends_on", "open:1", "open:2", "open:1"),))
    graph.put_extraction(
        Extraction(entry_id="open:1", content_hash="h1", vocab_version="v1", triples=())
    )

    assert graph.drop_entry_graph(["open:1"]) == 1
    assert graph.chunks_of("open:1", limit=10) == ()
    assert graph.neighbors("open:2", limit=10, caller=Caller.operator_tool()) == ()
    assert graph.get_extraction("open:1", "h1", "v1") is None
    # An entry with no graph data reports nothing to drop.
    assert graph.drop_entry_graph(["open:2"]) == 0


# -- the cache (FR-REL-08) -------------------------------------------------------


def test_the_extraction_cache_round_trips_and_prunes(store, graph):
    # Covers: FR-REL-08
    store.upsert(entry("open", 1))
    triples = (edge("depends_on", "open:1", "open:2", "open:1", pos=2),)
    graph.put_extraction(
        Extraction(
            entry_id="open:1", content_hash="h1", vocab_version="v1",
            triples=triples, model="test-model", rejected_count=1,
        )
    )
    hit = graph.get_extraction("open:1", "h1", "v1")
    assert hit is not None
    assert hit.triples == triples  # validated edges, not raw text
    assert hit.rejected_count == 1

    # A different key is a miss: a miss costs a model call, a hit costs
    # nothing.
    assert graph.get_extraction("open:1", "h2", "v1") is None
    assert graph.get_extraction("open:1", "h1", "v2") is None

    # The funnel's prune leaves only the current key.
    assert graph.prune_stale_extractions("open:1", content_hash="h2", vocab_version="v1") == 1
    assert graph.get_extraction("open:1", "h1", "v1") is None


# -- the rebuild (FR-REL-04) ----------------------------------------------------


def test_a_rebuild_restores_the_edge_layer_and_leaves_chunks_alone(store, graph):
    # Covers: FR-REL-04
    # IMP-1 from the test matrix: chunk rows are the derived document text
    # itself and cannot be recomputed without the sources -- a rebuild
    # recomputes the edge layer from the cache and leaves chunks to sync.
    store.upsert(entry("open", 1))
    store.upsert(entry("open", 2))
    graph.put_chunks("open:1", (Chunk(entry_id="open:1", position=1, text="x"),))
    graph.put_edges(
        "open:1",
        (
            edge("depends_on", "open:1", "open:2", "open:1"),
            edge("owned_by", "open:2", "open:1", "open:1", pos=None),
        ),
    )
    graph.put_extraction(
        Extraction(
            entry_id="open:1", content_hash="h1", vocab_version="v1",
            triples=(
                edge("depends_on", "open:1", "open:2", "open:1"),
                edge("owned_by", "open:2", "open:1", "open:1", pos=None),
            ),
        )
    )
    def claims(neighbors):
        return {
            (n.edge.kind, n.edge.subject_entry_id, n.edge.object_entry_id,
             n.edge.prov_entry_id, n.edge.prov_position)
            for n in neighbors
        }

    before = claims(graph.neighbors("open:1", limit=50, caller=Caller.operator_tool())) | claims(
        graph.neighbors("open:2", limit=50, caller=Caller.operator_tool())
    )

    graph.put_edges("open:1", ())  # the edge layer is wiped…
    report = graph.rebuild_all()
    assert report.entries == 1
    assert report.edges == 2
    after = claims(graph.neighbors("open:1", limit=50, caller=Caller.operator_tool())) | claims(
        graph.neighbors("open:2", limit=50, caller=Caller.operator_tool())
    )
    assert before == after  # …and comes back exact
    # Chunks survived: they belong to the document, not the cache.
    assert [c.text for c in graph.chunks_of("open:1", limit=10)] == ["x"]


def test_a_rebuild_skips_cache_rows_whose_document_moved_on(store, graph):
    # Covers: FR-REL-04, FR-REL-08
    store.upsert(entry("open", 1, content_hash="h2"))  # changed since cached
    graph.put_extraction(
        Extraction(
            entry_id="open:1", content_hash="h1", vocab_version="v1",
            triples=(edge("depends_on", "open:1", "open:2", "open:1"),),
        )
    )
    report = graph.rebuild_all()
    assert report.skipped == 1
    assert report.edges == 0


# -- the console's reads (FR-GRV-01, FR-GRV-02, NFR-GRP-04/06) -------------------


def test_top_nodes_are_ranked_by_connectivity_and_capped(store, graph):
    # Covers: FR-GRV-01, NFR-GRP-06
    for n in (1, 2, 3):
        store.upsert(entry("open", n))
    graph.put_edges(
        "open:1",
        (
            edge("depends_on", "open:1", "open:2", "open:1"),
            edge("depends_on", "open:1", "open:3", "open:1", pos=2),
        ),
    )
    ranked = graph.top_nodes(limit=10)
    assert ranked[0].entry_id == "open:1"  # degree 2
    assert ranked[0].degree == 2
    assert len(ranked) <= 3
    # The cap holds: one row out, whatever was asked.
    assert len(graph.top_nodes(limit=1)) == 1


def test_top_nodes_search_matches_any_language_and_ranks_exact_first(store, graph):
    # Covers: FR-GRV-05
    exact = Entry(
        id="open:9",
        type=EntryType.DOC,
        title={"en": "Gateway Notes"},
        location=Location(kind="gitlab", ref={"path": "9.md"}, url="https://x/open/9"),
        source_id="open",
        content_hash="h1",
        last_seen_at=NOW,
    )
    persian = Entry(
        id="open:4",
        type=EntryType.DOC,
        title={"fa": "درگاه پرداخت"},
        location=Location(kind="gitlab", ref={"path": "4.md"}, url="https://x/open/4"),
        source_id="open",
        content_hash="h1",
        last_seen_at=NOW,
    )
    for row in (exact, persian, entry("open", 2), entry("open", 3)):
        store.upsert(row)
    graph.put_edges("open:2", (edge("depends_on", "open:2", "open:3", "open:2"),))
    # A substring in any language of the title, case-insensitive.
    assert [n.entry_id for n in graph.top_nodes(limit=10, query="درگاه")] == ["open:4"]
    # Exact ranks before partial -- open:9 has no edges at all, yet leads;
    # among the partials, connectivity still decides (open:2 before open:3).
    found = graph.top_nodes(limit=10, query="gateway notes")
    assert [n.entry_id for n in found] == ["open:9", "open:2", "open:3"]


def test_node_counts_describe_one_entry(store, graph):
    # Covers: FR-GRV-02
    store.upsert(entry("open", 1))
    store.upsert(entry("open", 2))
    graph.put_chunks("open:1", (Chunk(entry_id="open:1", position=1, text="x"),))
    graph.put_edges("open:1", (edge("depends_on", "open:1", "open:2", "open:1"),))
    counts = graph.node_counts("open:1")
    assert counts.chunks == 1
    assert counts.edges == 1
    assert graph.node_counts("nowhere:1") is None


def test_the_query_role_can_read_the_graph_and_never_write_it(store):
    # Covers: FR-CHK-06
    # The MCP server reads the graph through this role; the funnel alone
    # writes it.
    from kb.adapters.outbound.provisioning import provision

    provision(store, reader_password="reader-test-only")

    with store._connection.cursor() as cursor:
        for table in ("graph_chunk", "graph_edge", "graph_extraction"):
            cursor.execute(
                f"""
                SELECT has_table_privilege('kb_reader', '{table}', 'SELECT') AS read,
                       has_table_privilege('kb_reader', '{table}', 'INSERT') AS insert,
                       has_table_privilege('kb_reader', '{table}', 'UPDATE') AS update,
                       has_table_privilege('kb_reader', '{table}', 'DELETE') AS delete
                """
            )
            rights = cursor.fetchone()
            assert rights["read"], table
            assert not (rights["insert"] or rights["update"] or rights["delete"]), table


def test_neighbors_are_bounded_by_kind_and_limit(store, graph):
    # Covers: NFR-GRP-04, NFR-GRP-06
    for n in range(1, 8):
        store.upsert(entry("open", n))
    dense = tuple(
        edge("depends_on", "open:1", f"open:{n}", "open:1", pos=n) for n in range(2, 8)
    )
    graph.put_edges("open:1", dense)
    operator = Caller.operator_tool()
    assert len(graph.neighbors("open:1", limit=3, caller=operator)) == 3
    assert len(graph.neighbors("open:1", kinds=["owned_by"], limit=10, caller=operator)) == 0
    assert len(graph.neighbors("open:1", kinds=["depends_on"], limit=10, caller=operator)) == 6