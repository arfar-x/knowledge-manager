"""Who is asking: the front door's caller resolver (FR-VIS-10/11)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from kb.adapters.inbound.mcp_server import build_app
from kb.application.use_cases.get_entry import GetEntry
from kb.application.use_cases.search_catalog import SearchCatalog
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeClock, FakeEntryStore

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)

OPEN = Entry(
    id="open:1",
    type=EntryType.DOC,
    title={"en": "Payment reconciliation"},
    summary={"en": "How refund retries are handled."},
    keywords=("refund",),
    location=Location(kind="confluence", ref={"page_id": "1"}, url="https://wiki/1"),
    source_id="open",
    last_seen_at=NOW - timedelta(hours=1),
)
CLOSED = OPEN.model_copy(update={"id": "closed:1", "source_id": "closed"})


class StubContainer:
    def __init__(self, store: FakeEntryStore) -> None:
        clock = FakeClock(NOW)
        self.store = store
        self.search = SearchCatalog(store, clock)
        self.get_entry = GetEntry(store, clock)


def app_for(**options):
    store = FakeEntryStore()
    store.upsert(OPEN)
    store.upsert(CLOSED)
    store.apply_visibility(
        {"open": SourceAccess(), "closed": SourceAccess(groups=["eng"])}, at=NOW
    )
    return build_app(StubContainer(store), **options)


def call(app, name, **arguments):
    tool = asyncio.run(app.get_tool(name))
    return asyncio.run(tool.run(arguments)).structured_content


def seen(app):
    out = call(app, "kb_search", queries=["refund"], catalog_queries=["refund"])
    return {hit["id"] for hit in out["hits"]}


def test_without_a_resolver_every_caller_is_anonymous():
    # Covers: FR-VIS-10
    app = app_for()
    assert seen(app) == {"open:1"}, "restricted sources are invisible to an anonymous caller"
    assert call(app, "kb_get", id="closed:1")["error"]["type"] == "not_found"


def test_the_resolver_decides_what_a_caller_sees():
    # Covers: FR-VIS-10
    member = app_for(resolve_caller=lambda: Caller.in_groups(["eng"]))
    assert seen(member) == {"open:1", "closed:1"}
    assert call(member, "kb_get", id="closed:1")["entry"]["id"] == "closed:1"

    outsider = app_for(resolve_caller=lambda: Caller.in_groups(["sales"]))
    assert seen(outsider) == {"open:1"}


def test_a_resolver_that_fails_leaves_the_caller_anonymous():
    # Covers: FR-VIS-11
    def broken() -> Caller:
        raise RuntimeError("identity provider unreachable")

    assert seen(app_for(resolve_caller=broken)) == {"open:1"}


def test_a_role_restricted_source_is_visible_only_to_a_role_holder():
    # Covers: FR-VIS-13
    store = FakeEntryStore()
    store.upsert(OPEN)
    store.upsert(CLOSED.model_copy(update={"id": "legal:1", "source_id": "legal"}))
    store.apply_visibility(
        {
            "open": SourceAccess(),
            "closed": SourceAccess(groups=["eng"]),
            "legal": SourceAccess(roles=["legal"]),
        },
        at=NOW,
    )

    assert seen(build_app(StubContainer(store))) == {"open:1"}

    holder = build_app(StubContainer(store), resolve_caller=lambda: Caller(roles=["legal"]))
    assert seen(holder) == {"open:1", "legal:1"}

    # A group is not a bypass of the role gate.
    group_only = build_app(StubContainer(store), resolve_caller=lambda: Caller.in_groups(["legal"]))
    assert seen(group_only) == {"open:1"}
