"""The tool surface an agent sees.

What matters here is not that fastmcp works, but that the surface is the one the
spec promises: the read-only tools, arguments a model can fill in without
reading the spec, and a structured error instead of an exception when the
catalog is down.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from kb.adapters.inbound.mcp_server import INSTRUCTIONS, build_app
from kb.application.use_cases.entity_hub import EntityHub
from kb.application.use_cases.get_entry import GetEntry
from kb.application.use_cases.impact import ImpactWalk
from kb.application.use_cases.related_context import RelatedContext
from kb.application.use_cases.search_catalog import SearchCatalog
from kb.application.use_cases.trace import TraceWalk
from kb.domain.code_graph import CodeEdge, CodeNode, Confidence, Evidence
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import Chunk, Edge
from kb.domain.identity import entry_id_for
from tests.application.fakes import (
    FakeClock,
    FakeCodeGraphStore,
    FakeEntryStore,
    FakeGraphStore,
)

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)

REFUNDS = Entry(
    id="confluence-eng:1",
    type=EntryType.DOC,
    title={"en": "Payment reconciliation", "fa": "تطبیق پرداخت"},
    summary={"en": "How refund retries are handled."},
    keywords=("refund", "retry", "بازپرداخت"),
    tags=("payments",),
    location=Location(kind="confluence", ref={"page_id": "1"}, url="https://wiki/1"),
    source_id="confluence-eng",
    last_seen_at=NOW - timedelta(hours=1),
)

GATEWAY = Entry(
    id="confluence-eng:9",
    type=EntryType.SYSTEM,
    title={"en": "Payments gateway"},
    keywords=("gateway",),
    location=Location(kind="confluence", ref={"page_id": "9"}, url="https://wiki/9"),
    source_id="confluence-eng",
    last_seen_at=NOW - timedelta(hours=1),
)


class StubContainer:
    def __init__(self, store: FakeEntryStore) -> None:
        clock = FakeClock(NOW)
        self.store = store
        self.graph = FakeGraphStore(store)
        self.search = SearchCatalog(store, clock, graph=self.graph)
        self.get_entry = GetEntry(store, clock)
        self.entity_hub = EntityHub(store)
        self.related = RelatedContext(store, self.graph)
        self.code_graph = FakeCodeGraphStore(store)
        self.impact = ImpactWalk(self.code_graph, entries=store)
        self.trace = TraceWalk(self.code_graph, entries=store)


@pytest.fixture()
def app():
    store = FakeEntryStore()
    store.upsert(REFUNDS)
    return build_app(StubContainer(store))


@pytest.fixture()
def tools(app):
    return {tool.name: tool for tool in asyncio.run(app.list_tools())}


def call(app, tool_name, **arguments):
    """Invoke a tool the way a client would, and hand back its payload."""
    tool = asyncio.run(app.get_tool(tool_name))
    return asyncio.run(tool.run(arguments)).structured_content


def test_exactly_the_read_only_tools_are_exposed(tools):
    # Covers: FR-MCP-01, FR-ANS-06
    # Anything that writes belongs to the operator CLI, not to a model. The
    # graph tools amend capability 003's "exactly two" (D-6, recorded in
    # specs/003-front-doors/spec.md in the same change); `kb_impact` and
    # `kb_trace` join the same way in capability 010's phases.
    assert set(tools) == {
        "kb_search", "kb_get", "kb_entity", "kb_related", "kb_impact", "kb_trace",
    }


def test_the_tool_schemas_tell_a_model_how_to_call_them(tools):
    # Covers: FR-MCP-02, FR-SRCH-12
    search = tools["kb_search"]
    parameters = search.parameters["properties"]
    assert set(parameters) == {
        "queries", "catalog_queries", "types", "tags", "limit", "include_summary", "language",
    }
    assert parameters["queries"]["type"] == "array", "several queries in one call"
    assert search.parameters["required"] == ["queries", "catalog_queries"]
    # The instructions that make this work have to reach the model, not just
    # the spec: search in both languages, and read the real document rather
    # than answering from the summary.
    assert "language" in parameters["queries"]["description"].lower()
    assert "language" in search.description.lower()
    assert "fetch" in search.description and "pointer, not a source" in search.description
    assert "language" in INSTRUCTIONS.lower()
    # The escalation path out of lean hits: paid once, in the description,
    # never in a response.
    assert "include_summary" in search.description and "kb_get" in search.description
    # The relations signal is named in the description, with the deep-dive
    # door pointed at (FR-SRCH-14).
    assert "relations" in search.description and "kb_related" in search.description


def test_search_returns_hits_with_the_next_call_to_make(app):
    # Covers: FR-MCP-02, FR-ENT-09
    payload = call(app, "kb_search", queries=["refund retries", "بازپرداخت"], catalog_queries=["refund retries"])
    assert [hit["id"] for hit in payload["hits"]] == [REFUNDS.id]
    hit = payload["hits"][0]
    assert hit["fetch"] == {"tool": "confluence_get_page", "args": {"page_id": "1"}}
    assert hit["stale"] is False
    assert "body" not in hit and "content" not in hit, "the catalog never hands back document text"


def test_search_hits_carry_no_summary_unless_the_model_asks(app):
    # Covers: FR-SRCH-12
    lean = call(app, "kb_search", queries=["refund retries"], catalog_queries=["refund retries"])
    assert "summary" not in lean["hits"][0]
    rich = call(
        app, "kb_search", queries=["refund retries"], catalog_queries=["refund retries"],
        include_summary=True,
    )
    assert rich["hits"][0]["summary"] == {"en": "How refund retries are handled."}


def test_the_language_argument_narrows_the_title(app):
    # Covers: FR-SRCH-13
    payload = call(
        app, "kb_search", queries=["refund retries"], catalog_queries=["refund retries"],
        language="en",
    )
    assert payload["hits"][0]["title"] == {"en": "Payment reconciliation"}


def test_search_carries_a_bounded_relations_signal():
    # Covers: FR-SRCH-14
    store = FakeEntryStore()
    store.upsert(REFUNDS)
    store.upsert(GATEWAY)
    container = StubContainer(store)
    container.graph.put_edges(REFUNDS.id, [
        Edge(kind="depends_on", subject_entry_id=REFUNDS.id, object_entry_id=GATEWAY.id,
             prov_entry_id=REFUNDS.id),
    ])
    payload = call(
        build_app(container), "kb_search",
        queries=["refund retries"], catalog_queries=["refund retries"],
    )
    assert payload["relations"] == [
        {
            "hit": REFUNDS.id,
            "kind": "depends_on",
            "direction": "out",
            "other": {"id": GATEWAY.id, "title": {"en": "Payments gateway"}},
        }
    ]
    # With no edges there is no signal: the key is simply not there.
    plain = call(
        build_app(StubContainer(store)), "kb_search",
        queries=["refund retries"], catalog_queries=["refund retries"],
    )
    assert "relations" not in plain


def test_search_reports_an_empty_catalog_rather_than_failing(app):
    payload = call(app, "kb_search", queries=["quarterly hiring plan"], catalog_queries=["quarterly hiring plan"])
    assert payload["hits"] == []
    assert payload["notes"] == ["nothing in the catalog matched"]


def test_get_returns_one_entry_and_a_structured_not_found(app):
    # Covers: FR-MCP-01
    assert call(app, "kb_get", id=REFUNDS.id)["entry"]["id"] == REFUNDS.id
    assert call(app, "kb_get", id="nope")["error"]["type"] == "not_found"


def test_an_unknown_type_filter_is_reported_not_raised(app):
    # Covers: FR-MCP-03
    payload = call(app, "kb_search", queries=["refund"], catalog_queries=["refund"], types=["diagram"])
    assert payload["error"]["type"] == "bad_argument"


def test_a_catalog_that_is_down_returns_an_error_the_agent_can_explain(app, monkeypatch):
    # Covers: FR-MCP-03
    # An exception here would fail the whole turn over a search that was only
    # meant to add context.
    def explode(*args, **kwargs):
        raise OSError("server closed the connection unexpectedly")

    monkeypatch.setattr(SearchCatalog, "execute", explode)
    monkeypatch.setattr(GetEntry, "execute", explode)

    for payload in (call(app, "kb_search", queries=["refund"], catalog_queries=["refund"]), call(app, "kb_get", id=REFUNDS.id)):
        assert payload["error"]["type"] == "catalog_unavailable"
        assert "server closed" in payload["error"]["message"]


def test_the_server_asks_for_no_credentials(app):
    # Covers: FR-MCP-04
    # The catalog is shared: there is nothing per-user to supply, so there is
    # no auth provider and no credential-shaped tool argument to spoof.
    assert app.auth is None
    for tool in asyncio.run(app.list_tools()):
        names = set(tool.parameters["properties"])
        assert not {"token", "password", "credential", "api_key", "user"} & names


def test_kb_get_says_when_to_answer_from_content_and_when_to_go_elsewhere(tools):
    # Covers: FR-CNT-13
    get = tools["kb_get"]
    description = get.description
    assert "content.text" in description and "next_offset" in description
    assert "truncated" in description and "location.url" in description
    assert "fetch" in description, "the fallback when there is no content"
    assert set(get.parameters["properties"]) == {"id", "offset"}
    assert get.parameters["required"] == ["id"]
    assert "next_offset" in get.parameters["properties"]["offset"]["description"]


def test_kb_get_hands_back_a_page_of_kept_text():
    # Covers: FR-CNT-08, FR-CNT-12
    from kb.domain.content import prepare

    adr = Entry(
        id="gitlab-adrs:7",
        type=EntryType.SPEC,
        title={"en": "ADR-7"},
        location=Location(kind="gitlab", ref={"path": "docs/adr-7.md"}, url="https://gitlab/adr-7"),
        source_id="gitlab-adrs",
        source_version="sha-1",
        last_seen_at=NOW,
    )
    store = FakeEntryStore()
    store.upsert(adr)
    store.upsert(REFUNDS)
    store.put_content(adr.id, prepare("We chose Postgres.", 1024), source_version="sha-1")
    app = build_app(StubContainer(store))

    payload = call(app, "kb_get", id=adr.id)
    assert payload["content"] == {
        "text": "We chose Postgres.",
        "offset": 0,
        "total_chars": 18,
        "next_offset": None,
        "truncated": False,
        "original_bytes": 18,
    }
    assert payload["fetch"] == {"tool": "kb_get", "args": {"id": adr.id}}
    assert call(app, "kb_get", id=adr.id, offset=9)["content"]["text"] == "Postgres."
    assert call(app, "kb_get", id=REFUNDS.id)["content"] is None


def test_a_question_in_another_language_reaches_the_catalog_through_catalog_queries(app, tools):
    # Covers: FR-MCP-05
    # The user's words match nothing in an English catalog; the rewrite does.
    only_theirs = call(app, "kb_search", queries=["تلاش مجدد بازپرداخت چطور کار می‌کند"], catalog_queries=[" "])
    assert only_theirs["error"]["type"] == "bad_argument", "a blank rewrite is refused, not searched"
    assert "catalog_queries" in only_theirs["error"]["message"] and "en" in only_theirs["error"]["message"]

    both = call(
        app,
        "kb_search",
        queries=["تلاش مجدد بازپرداخت چطور کار می‌کند"],
        catalog_queries=["how are refund retries handled"],
    )
    assert [hit["id"] for hit in both["hits"]] == [REFUNDS.id]
    assert "how are refund retries handled" in " ".join(both["queries"])
    assert "required" in tools["kb_search"].parameters["properties"]["catalog_queries"]["description"].lower()


def test_the_description_names_the_catalogs_languages():
    # Covers: FR-MCP-05
    store = FakeEntryStore()
    persian_catalog = build_app(StubContainer(store), ("en", "fa"))
    search = {t.name: t for t in asyncio.run(persian_catalog.list_tools())}["kb_search"]
    assert "en and fa" in search.description


# -- the graph tools (specs/009-knowledge-graph, D-6) --------------------------


def test_the_graph_tools_schemas_tell_a_model_how_to_call_them(tools):
    # Covers: FR-MCP-02
    entity = tools["kb_entity"]
    assert set(entity.parameters["properties"]) == {"name", "limit"}
    assert entity.parameters["required"] == ["name"]
    related = tools["kb_related"]
    assert set(related.parameters["properties"]) == {"id", "kinds", "limit", "offset"}
    assert related.parameters["required"] == ["id"]
    # The descriptions carry what the docstrings cannot: when to call first,
    # and that neighbours are claims to verify, not live facts.
    assert "FIRST call" in entity.description
    assert "kb_search" in entity.description  # the not-found way out
    assert "limit" in entity.description  # the way out of a sampled facet
    assert "before relying on a claim" in related.description
    # The paging way past the cap is named in the description (FR-REL-13).
    assert "next_offset" in related.description


def test_kb_entity_returns_one_hub_with_the_next_call_to_make(app):
    # Covers: FR-GRP-01, FR-GRP-02
    payload = call(app, "kb_entity", **{"name": "refund"})
    assert payload["normalized"] == "refund"
    assert payload["source_count"] == 1
    facet = payload["facets"][0]
    assert facet["source_id"] == "confluence-eng"
    assert facet["entry_count"] == 1
    # A one-entry hub is whole, not sampled (FR-GRP-07).
    assert payload["truncated"] is False
    entry = facet["entries"][0]
    assert entry["id"] == REFUNDS.id
    assert entry["fetch"] == {"tool": "confluence_get_page", "args": {"page_id": "1"}}


def test_kb_entity_not_found_is_indistinguishable_from_a_miss(app):
    # Covers: FR-GRP-05
    payload = call(app, "kb_entity", **{"name": "no such thing anywhere"})
    assert payload["error"]["type"] == "not_found"
    assert "kb_search" in payload["error"]["message"]


def test_kb_related_returns_neighbors_with_provenance_and_fetch_hints():
    # Covers: FR-REL-06, FR-CHK-03
    store = FakeEntryStore()
    store.upsert(REFUNDS)
    ledger = Entry(
        id="confluence-eng:2",
        type=EntryType.DOC,
        title={"en": "Refund ledger"},
        location=Location(kind="confluence", ref={"page_id": "2"}, url="https://wiki/2"),
        source_id="confluence-eng",
        last_seen_at=NOW,
    )
    store.upsert(ledger)
    container = StubContainer(store)
    container.graph.put_edges(
        REFUNDS.id,
        (
            Edge(
                kind="depends_on",
                subject_entry_id=REFUNDS.id,
                object_entry_id=ledger.id,
                prov_entry_id=REFUNDS.id,
                prov_position=1,
            ),
        ),
    )
    container.graph.put_chunks(
        REFUNDS.id, (Chunk(entry_id=REFUNDS.id, position=1, text="Retries run three times."),)
    )
    app = build_app(container)

    payload = call(app, "kb_related", id=REFUNDS.id)
    assert payload["entry"]["id"] == REFUNDS.id
    (neighbor,) = payload["neighbors"]
    assert neighbor["kind"] == "depends_on"
    assert neighbor["direction"] == "out"
    assert neighbor["other"]["id"] == ledger.id
    assert neighbor["other"]["fetch"] == {"tool": "confluence_get_page", "args": {"page_id": "2"}}
    assert neighbor["prov_entry_id"] == REFUNDS.id
    assert neighbor["prov_position"] == 1
    # The claim in its own words -- an excerpt, not the whole document.
    assert neighbor["prov_excerpt"] == "Retries run three times."
    assert payload["chunks"] == [{"position": 1, "text": "Retries run three times."}]

    assert call(app, "kb_related", id="nope")["error"]["type"] == "not_found"


def test_kb_related_pages_its_neighbours():
    # Covers: FR-REL-13
    # The model walks past the per-call cap: offset in, next_offset out,
    # null on the last page.
    store = FakeEntryStore()
    store.upsert(REFUNDS)
    edges = []
    for n in (2, 3, 4):
        other = Entry(
            id=f"confluence-eng:{n}",
            type=EntryType.DOC,
            title={"en": f"Refund page {n}"},
            location=Location(kind="confluence", ref={"page_id": str(n)}, url=f"https://wiki/{n}"),
            source_id="confluence-eng",
            last_seen_at=NOW,
        )
        store.upsert(other)
        edges.append(
            Edge(
                kind="depends_on",
                subject_entry_id=REFUNDS.id,
                object_entry_id=other.id,
                prov_entry_id=REFUNDS.id,
                prov_position=1,
            )
        )
    container = StubContainer(store)
    container.graph.put_edges(REFUNDS.id, edges)
    app = build_app(container)

    first = call(app, "kb_related", id=REFUNDS.id, limit=2)
    assert [n["other"]["id"] for n in first["neighbors"]] == [
        "confluence-eng:2", "confluence-eng:3",
    ]
    assert first["next_offset"] == 2
    second = call(app, "kb_related", id=REFUNDS.id, limit=2, offset=2)
    assert [n["other"]["id"] for n in second["neighbors"]] == ["confluence-eng:4"]
    assert second["next_offset"] is None


def test_the_impact_tool_schema_tells_a_model_how_to_call_it(tools):
    # Covers: FR-MCP-02
    impact = tools["kb_impact"]
    assert set(impact.parameters["properties"]) == {"target", "depth", "limit"}
    assert impact.parameters["required"] == ["target"]
    # The description carries what the docstring cannot: what the answer is,
    # and how much to trust a single hop.
    assert "blast radius" in impact.description
    assert "kb_get" in impact.description  # the way out of a hop


def test_kb_impact_answers_what_breaks_with_the_walks_evidence():
    # Covers: FR-ANS-01, FR-ANS-02
    store = FakeEntryStore()
    store.upsert(
        Entry(
            id=entry_id_for("open", "org/open"),
            type=EntryType.SYSTEM,
            title={"en": "org/open"},
            location=Location(
                kind="gitlab", ref={"project": "org/open"},
                url="https://git.example.com/org/open",
            ),
            source_id="open",
            owner_team="platform",
        )
    )
    container = StubContainer(store)
    ev = Evidence(file="handler.py", line=7, blob="c" * 40)
    container.code_graph.nodes.extend(
        [
            CodeNode(
                source_id="open", project_path="org/open", node_key="endpoint",
                kind="endpoint", label="/v1/things", evidence=ev,
            ),
            CodeNode(
                source_id="open", project_path="org/open", node_key="handler",
                kind="function", label="handler()", evidence=ev,
            ),
        ]
    )
    container.code_graph.edges.append(
        CodeEdge(
            source_id="open", project_path="org/open", relation="call",
            from_key="handler", to_source_id="open", to_project_path="org/open",
            to_key="endpoint", confidence=Confidence.EXTRACTED, evidence=ev,
        )
    )
    app = build_app(container)

    payload = call(app, "kb_impact", target="/v1/things")
    assert payload["status"] == "ok"
    (hop,) = payload["hops"]
    assert hop["node_key"] == "handler"
    assert hop["direct"] is True and hop["level"] == 1
    assert hop["relation"] == "call"
    assert hop["evidence"]["line"] == 7  # the connecting edge's evidence
    (group,) = payload["projects"]
    assert group["owner_team"] == "platform"
    assert group["system_entry_id"] == entry_id_for("open", "org/open")
    assert payload["truncated"] is False
    assert payload["caps"] == {"depth": 5, "results": 200}
    # Read-only: the walk wrote nothing to the catalog.
    assert store.upserts == 1


def test_kb_impact_reads_not_found_without_revealing():
    # Covers: FR-ANS-04
    app = build_app(StubContainer(FakeEntryStore()))
    payload = call(app, "kb_impact", target="/v1/secrets")
    assert payload["error"]["type"] == "not_found"
    # The payload names nothing -- not even the query it was asked with.
    assert "/v1/secrets" not in str(payload)


def test_the_trace_tool_schema_tells_a_model_how_to_call_it(tools):
    # Covers: FR-MCP-02
    trace = tools["kb_trace"]
    assert set(trace.parameters["properties"]) == {"start", "direction"}
    assert trace.parameters["required"] == ["start"]
    # The description carries what the docstring cannot: what the answer is,
    # and what a stopped chain means.
    assert "trace" in trace.description
    assert "boundary" in trace.description


def test_kb_trace_answers_what_happens_with_the_paths_evidence():
    # Covers: FR-ANS-03, FR-ANS-06
    store = FakeEntryStore()
    for source, project, team in (
        ("svc-a", "org/a", "platform"), ("svc-b", "org/b", "payments"),
    ):
        store.upsert(
            Entry(
                id=entry_id_for(source, project),
                type=EntryType.SYSTEM,
                title={"en": project},
                location=Location(
                    kind="gitlab", ref={"project": project},
                    url=f"https://git.example.com/{project}",
                ),
                source_id=source,
                owner_team=team,
            )
        )
    container = StubContainer(store)
    ev = Evidence(file="relay.py", line=8, blob="c" * 40)
    event = CodeNode(
        source_id="svc-a", project_path="org/a", node_key="order.created",
        kind="event", label="order.created", evidence=ev,
    )
    topic = CodeNode(
        source_id="svc-b", project_path="org/b", node_key="orders",
        kind="topic", label="orders", evidence=ev,
    )
    container.code_graph.nodes.extend([event, topic])
    container.code_graph.edges.append(
        CodeEdge(
            source_id="svc-a", project_path="org/a", relation="relays",
            from_key="order.created", to_source_id="svc-b", to_project_path="org/b",
            to_key="orders", confidence=Confidence.EXTRACTED, evidence=ev,
        )
    )
    app = build_app(container)

    payload = call(app, "kb_trace", start="order.created")
    assert payload["status"] == "ok"
    assert payload["direction"] == "downstream"
    (hop,) = payload["hops"]
    assert hop["node_key"] == "orders"
    assert hop["level"] == 1
    assert hop["relation"] == "relays"
    assert hop["evidence"]["line"] == 8
    assert hop["owner_team"] == "payments"
    assert payload["truncated"] is False
    # Read-only: the trace wrote nothing to the catalog.
    assert store.upserts == 2


def test_kb_trace_reads_not_found_without_revealing():
    # Covers: FR-ANS-04
    app = build_app(StubContainer(FakeEntryStore()))
    payload = call(app, "kb_trace", start="order.secrets")
    assert payload["error"]["type"] == "not_found"
    assert "order.secrets" not in str(payload)


def test_a_bad_direction_is_reported_not_raised(app):
    # Covers: FR-MCP-03
    payload = call(app, "kb_trace", start="order.created", direction="sideways")
    assert payload["error"]["type"] == "bad_argument"
