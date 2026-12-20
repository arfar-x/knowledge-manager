"""The console's graph surface: read-only, bounded, operator-scoped.

The route set itself is part of the contract (FR-GRV-04): every graph route
is a GET, there is no full-graph route, and the console's database role holds
no write grant on any graph table (the grant half is proven in
tests/integration/test_admin_schema.py).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kb.adapters.inbound.admin import build_app
from kb.adapters.inbound.admin.app import AdminServices
from kb.application.use_cases.related_context import RelatedContext
from kb.config import AdminSettings
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import Chunk, Edge
from kb.domain.visibility import SourceAccess
from tests.adapters.test_admin import CSRF, TOKEN, make_client, world  # noqa: F401 - fixture reuse
from tests.application.fakes import FakeGraphStore

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)

GATEWAY = Entry(
    id="confluence-eng:10",
    type=EntryType.DOC,
    title={"en": "Payments gateway"},
    summary={"en": "What the gateway is."},
    location=Location(kind="confluence", ref={"page_id": "10"}, url="https://wiki/10"),
    source_id="confluence-eng",
    last_seen_at=NOW,
)
REFUNDS = Entry(
    id="confluence-eng:11",
    type=EntryType.DOC,
    title={"en": "Refund retries"},
    location=Location(kind="confluence", ref={"page_id": "11"}, url="https://wiki/11"),
    source_id="confluence-eng",
    last_seen_at=NOW,
)
DEPENDS = Edge(
    kind="depends_on",
    subject_entry_id=GATEWAY.id,
    object_entry_id=REFUNDS.id,
    prov_entry_id=GATEWAY.id,
    prov_position=1,
)


@pytest.fixture()
def graph_world(world: AdminServices):
    """The console wired to a graph layer over seeded entries."""
    world.graph = FakeGraphStore(world.store)
    world.related = RelatedContext(world.store, world.graph)
    world.store.upsert(GATEWAY)
    world.store.upsert(REFUNDS)
    world.graph.put_edges(GATEWAY.id, (DEPENDS,))
    world.graph.put_chunks(
        GATEWAY.id, (Chunk(entry_id=GATEWAY.id, position=1, text="The gateway runs payments."),)
    )
    return world


@pytest.fixture()
def graph_client(graph_world):
    client = make_client(graph_world)
    assert client.post("/api/session", json={"token": TOKEN}, headers=CSRF).status_code == 200
    return client


# -- the route set itself (FR-GRV-01, FR-GRV-04) --------------------------------


def test_the_graph_surface_is_get_only_and_has_no_full_graph_route(graph_world):
    # Covers: FR-GRV-01, FR-GRV-04
    from starlette.routing import Route

    app = build_app(settings=AdminSettings(token=TOKEN), services=graph_world)
    graph_routes = [
        route
        for route in app.routes
        if isinstance(route, Route) and route.path.startswith("/api/graph")
    ]
    assert {route.path for route in graph_routes} == {
        "/api/graph/top",
        "/api/graph/nodes/{entry_id}",
        "/api/graph/nodes/{entry_id}/relations",
        "/api/graph/nodes/{entry_id}/chunks",
    }
    for route in graph_routes:
        # Starlette adds HEAD beside GET; nothing else may appear.
        assert route.methods <= {"GET", "HEAD"}, route.path
        assert "GET" in route.methods, route.path


def test_an_unauthenticated_caller_gets_no_graph_data(graph_world):
    # Covers: FR-GRV-04 (the console's session rules still apply)
    anonymous = make_client(graph_world)
    assert anonymous.get("/api/graph/top").status_code == 401
    assert anonymous.post("/api/graph/top").status_code in (401, 403, 405)


# -- the overview (FR-GRV-01) ----------------------------------------------------


def test_the_overview_shows_top_nodes_ranked_and_capped(graph_client):
    # Covers: FR-GRV-01
    payload = graph_client.get("/api/graph/top").json()
    assert [node["entry_id"] for node in payload["nodes"]][0] == GATEWAY.id
    assert payload["nodes"][0]["degree"] == 1
    assert payload["nodes"][0]["title"] == {"en": "Payments gateway"}
    # The cap holds: one row out, whatever was asked.
    assert len(graph_client.get("/api/graph/top?limit=1").json()["nodes"]) == 1


def test_the_overview_searches_titles_exact_match_first(graph_client, graph_world):
    # Covers: FR-GRV-05
    overview = Entry(
        id="confluence-eng:09",
        type=EntryType.DOC,
        title={"en": "Payments gateway overview"},
        summary={"en": "Broader notes on the gateway."},
        location=Location(kind="confluence", ref={"page_id": "9"}, url="https://wiki/9"),
        source_id="confluence-eng",
        last_seen_at=NOW,
    )
    graph_world.store.upsert(overview)
    graph_world.graph.put_edges(
        overview.id,
        (
            Edge(
                kind="about",
                subject_entry_id=overview.id,
                object_entry_id=GATEWAY.id,
                prov_entry_id=overview.id,
                prov_position=1,
            ),
            Edge(
                kind="about",
                subject_entry_id=overview.id,
                object_entry_id=REFUNDS.id,
                prov_entry_id=overview.id,
                prov_position=2,
            ),
        ),
    )
    # A partial (like / phrase) term, case-insensitive:
    ids = [n["entry_id"] for n in graph_client.get("/api/graph/top?q=refund").json()["nodes"]]
    assert ids == [REFUNDS.id]
    # The exact title outranks the longer one that merely contains it, even
    # though the longer one's id sorts first.
    ids = [
        n["entry_id"]
        for n in graph_client.get("/api/graph/top", params={"q": "Payments gateway"}).json()["nodes"]
    ]
    assert ids == [GATEWAY.id, overview.id]


# -- the detail (FR-GRV-02) -------------------------------------------------------


def test_a_node_detail_carries_the_catalog_record_counts_and_fetch(graph_client):
    # Covers: FR-GRV-02
    payload = graph_client.get(f"/api/graph/nodes/{GATEWAY.id}").json()
    assert payload["entry"]["id"] == GATEWAY.id
    assert payload["entry"]["location"]["url"] == "https://wiki/10"
    assert payload["counts"] == {"chunks": 1, "edges": 1}
    assert payload["fetch"] == {"tool": "confluence_get_page", "args": {"page_id": "10"}}
    assert graph_client.get("/api/graph/nodes/nowhere:1").status_code == 404


def test_the_relations_panel_is_bounded_and_carries_provenance(graph_client):
    # Covers: FR-GRV-02, NFR-GRP-06
    payload = graph_client.get(f"/api/graph/nodes/{GATEWAY.id}/relations").json()
    (neighbor,) = payload["neighbors"]
    assert neighbor["kind"] == "depends_on"
    assert neighbor["direction"] == "out"
    assert neighbor["other"]["id"] == REFUNDS.id
    assert neighbor["prov_entry_id"] == GATEWAY.id
    assert neighbor["prov_excerpt"] == "The gateway runs payments."
    assert graph_client.get("/api/graph/nodes/nowhere:1/relations").status_code == 404
    # The kinds filter keeps the answer to what was asked.
    assert graph_client.get(
        f"/api/graph/nodes/{GATEWAY.id}/relations?kinds=owned_by"
    ).json()["neighbors"] == []


def test_the_relations_panel_pages_like_the_tool(graph_world, graph_client):
    # Covers: FR-REL-13
    # The console's door pages exactly as kb_related does: offset in,
    # next_offset out, null on the last page.
    for n in range(2, 6):
        other = Entry(
            id=f"jira-eng:PROJX-{n}",
            type=EntryType.DOC,
            title={"en": f"Issue {n}"},
            location=Location(kind="jira", ref={"issue_key": f"PROJX-{n}"}, url=f"https://jira/{n}"),
            source_id="jira-eng",
            last_seen_at=NOW,
        )
        graph_world.store.upsert(other)
    graph_world.graph.put_edges(
        GATEWAY.id,
        (DEPENDS,)
        + tuple(
            Edge(
                kind="depends_on",
                subject_entry_id=GATEWAY.id,
                object_entry_id=f"jira-eng:PROJX-{n}",
                prov_entry_id=GATEWAY.id,
                prov_position=1,
            )
            for n in range(2, 6)
        ),
    )

    first = graph_client.get(f"/api/graph/nodes/{GATEWAY.id}/relations?limit=2").json()
    assert len(first["neighbors"]) == 2
    assert first["next_offset"] == 2
    second = graph_client.get(
        f"/api/graph/nodes/{GATEWAY.id}/relations", params={"limit": 2, "offset": 2}
    ).json()
    assert len(second["neighbors"]) == 2
    assert second["next_offset"] == 4
    third = graph_client.get(
        f"/api/graph/nodes/{GATEWAY.id}/relations", params={"limit": 2, "offset": 4}
    ).json()
    assert len(third["neighbors"]) == 1
    assert third["next_offset"] is None


def test_the_chunks_panel_shows_positions(graph_client):
    # Covers: FR-GRV-02, FR-CHK-05
    payload = graph_client.get(f"/api/graph/nodes/{GATEWAY.id}/chunks").json()
    assert payload["chunks"] == [{"position": 1, "text": "The gateway runs payments."}]


# -- the operator scope (FR-GRV-03) -----------------------------------------------


def test_the_console_sees_every_source(graph_world, graph_client):
    # Covers: FR-GRV-03
    # A source restricted to a group still shows in the console: the RBAC
    # filtering governs the model-facing doors, not this surface.
    graph_world.store.apply_visibility(
        {"confluence-eng": SourceAccess(groups={"eng"})}, at=NOW
    )
    payload = graph_client.get(f"/api/graph/nodes/{GATEWAY.id}").json()
    assert payload["entry"]["id"] == GATEWAY.id
    assert graph_client.get("/api/graph/top").json()["nodes"]