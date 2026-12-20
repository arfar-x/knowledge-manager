from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kb.application.use_cases.search_catalog import SearchCatalog
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import Edge
from kb.domain.merge import Override
from tests.application.fakes import FakeClock, FakeEntryStore, FakeGraphStore

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)

REFUNDS = Entry(
    id="confluence-eng:1",
    type=EntryType.DOC,
    title={"en": "Payment reconciliation", "fa": "تطبیق پرداخت"},
    summary={"en": "How refund retries are handled.", "fa": "بازپرداخت"},
    keywords=("refund", "retry", "بازپرداخت"),
    tags=("payments",),
    location=Location(kind="confluence", ref={"page_id": "1"}, url="https://wiki/1"),
    source_id="confluence-eng",
    last_seen_at=NOW - timedelta(hours=1),
)
ONBOARDING = Entry(
    id="confluence-eng:2",
    type=EntryType.DOC,
    title={"en": "Onboarding"},
    keywords=("onboarding",),
    tags=("people",),
    location=Location(kind="confluence", ref={"page_id": "2"}, url="https://wiki/2"),
    source_id="confluence-eng",
    last_seen_at=NOW - timedelta(hours=1),
)
GLOSSARY = Entry(
    id="confluence-eng:3",
    type=EntryType.TERM,
    title={"en": "Refund"},
    keywords=("refund",),
    location=Location(kind="confluence", ref={"page_id": "3"}, url="https://wiki/3"),
    source_id="confluence-eng",
    last_seen_at=NOW - timedelta(hours=1),
)


@pytest.fixture()
def search():
    store = FakeEntryStore()
    for entry in (REFUNDS, ONBOARDING, GLOSSARY):
        store.upsert(entry)
    return store, SearchCatalog(store, FakeClock(NOW))


def test_a_question_finds_a_document_whose_title_uses_other_words(search):
    # Covers: AS-01, FR-SRCH-01
    # The reason the catalog exists: "refund retries" must reach a page called
    # "Payment reconciliation", which keyword search over the wiki cannot do.
    _, catalog = search
    result = catalog.execute(["how do we handle refund retries?"])
    assert result.hits[0].entry.id == REFUNDS.id


def test_a_query_in_one_language_finds_a_document_summarized_in_both(search):
    # Covers: AS-02, FR-TXT-03
    _, catalog = search
    result = catalog.execute(["بازپرداخت"])
    assert [hit.entry.id for hit in result.hits] == [REFUNDS.id]


def test_both_phrasings_of_one_question_are_fused(search):
    # Covers: FR-SRCH-01
    _, catalog = search
    result = catalog.execute(["refund retries", "بازپرداخت"])
    assert result.hits[0].entry.id == REFUNDS.id
    assert result.queries == ("refund retries", "بازپرداخت")


def test_results_carry_the_next_call_to_make(search):
    # Covers: FR-ENT-09
    _, catalog = search
    hit = catalog.execute(["refund"]).hits[0]
    assert hit.fetch_hint == {"tool": "confluence_get_page", "args": {"page_id": hit.entry.location.ref["page_id"]}}


def test_type_and_tag_filters_narrow_the_search(search):
    # Covers: FR-SRCH-03
    _, catalog = search
    assert [h.entry.id for h in catalog.execute(["refund"], types=[EntryType.TERM]).hits] == [GLOSSARY.id]
    assert [h.entry.id for h in catalog.execute(["refund"], tags=["payments"]).hits] == [REFUNDS.id]


def test_limit_is_respected(search):
    # Covers: FR-SRCH-03
    _, catalog = search
    assert len(catalog.execute(["refund"], limit=1).hits) == 1


def test_excluded_entries_never_appear_and_do_not_consume_a_slot(search):
    # Covers: FR-SRCH-04, FR-OVR-04
    store, catalog = search
    store.set_override(Override(entry_id=REFUNDS.id, exclude=True, note="duplicate"))
    ids = [hit.entry.id for hit in catalog.execute(["refund"], limit=1).hits]
    assert ids == [GLOSSARY.id]


def test_overridden_text_is_what_the_agent_sees(search):
    # Covers: FR-SRCH-06
    store, catalog = search
    store.set_override(Override(entry_id=REFUNDS.id, summary={"en": "Corrected by a human."}))
    hit = catalog.execute(["refund retries"]).hits[0]
    assert hit.entry.summary["en"] == "Corrected by a human."
    assert "بازپرداخت" in hit.entry.summary["fa"]


def test_soft_deleted_entries_drop_out_of_search(search):
    # Covers: FR-SRCH-04
    store, catalog = search
    store.mark_missing([REFUNDS.id], at=NOW)
    assert REFUNDS.id not in [hit.entry.id for hit in catalog.execute(["refund"]).hits]


def test_a_stale_entry_is_flagged_not_hidden(search):
    # Covers: FR-SRCH-05
    store, catalog = search
    store.upsert(REFUNDS.model_copy(update={"last_seen_at": NOW - timedelta(days=5)}))
    hit = catalog.execute(["refund retries"]).hits[0]
    # Still returned: the agent reads the live document anyway, and a stale
    # pointer beats no pointer.
    assert hit.entry.id == REFUNDS.id
    assert hit.stale is True


def test_a_search_that_finds_nothing_is_logged_as_a_gap(search):
    # Covers: FR-SRCH-07, AS-03
    # Half of the scenario: the query is recorded, so what nobody wrote down
    # becomes a ranked list. The other half -- the agent saying so instead of
    # guessing -- is the instruction asserted in tests/test_deployment.py.
    store, catalog = search
    result = catalog.execute(["quarterly hiring plan"])
    assert result.hits == ()
    assert store.misses and "quarterly hiring plan" in store.misses[0][0]


def test_an_empty_or_punctuation_only_query_is_not_logged_as_a_gap(search):
    # Covers: FR-SRCH-07
    store, catalog = search
    result = catalog.execute(["", "   ", "???"])
    assert result.hits == ()
    assert result.notes == ("no searchable terms in the query",)
    assert store.misses == []


def test_duplicate_queries_are_searched_once(search):
    # Covers: FR-SRCH-08
    store, catalog = search
    searched: list[str] = []
    original = store.search

    def spy(query, **kwargs):
        searched.append(query)
        return original(query, **kwargs)

    store.search = spy
    catalog.execute(["Refund", "refund", "refund!"])
    assert searched == ["refund"]


def test_long_queries_are_truncated_before_reaching_the_store(search):
    # Covers: FR-SRCH-08
    store, catalog = search
    seen: list[str] = []
    original = store.search

    def spy(query, **kwargs):
        seen.append(query)
        return original(query, **kwargs)

    store.search = spy
    catalog.execute(["refund " * 500])
    assert len(seen[0]) <= 500


def test_a_hit_is_a_lean_pointer_and_carries_no_summary(search):
    # Covers: FR-SRCH-12
    # The token economy of the whole tool: a hit says which document answers
    # and where, and nothing the model has not asked for.
    _, catalog = search
    hit = catalog.execute(["refund retries"]).hits[0]
    payload = hit.tool_payload()
    assert "summary" not in payload
    assert payload["title"]["en"] == "Payment reconciliation"
    assert payload["fetch"] is not None


def test_include_summary_brings_the_summaries_back(search):
    # Covers: FR-SRCH-12
    _, catalog = search
    hit = catalog.execute(["refund retries"]).hits[0]
    assert hit.tool_payload(include_summary=True)["summary"] == dict(REFUNDS.summary)


def test_language_narrows_the_title_and_falls_back_when_the_entry_lacks_it(search):
    # Covers: FR-SRCH-13
    _, catalog = search
    hits = {hit.entry.id: hit for hit in catalog.execute(["refund", "onboarding"]).hits}
    assert hits[REFUNDS.id].tool_payload(language="en")["title"] == {"en": "Payment reconciliation"}
    # ONBOARDING has no Persian title: it keeps every language it has, not an
    # empty title -- a narrower request never blanks out what the model needs.
    assert hits[ONBOARDING.id].tool_payload(language="fa")["title"] == {"en": "Onboarding"}


def test_search_carries_a_bounded_relations_signal_of_its_hits(search):
    # Covers: FR-SRCH-14
    store, plain = search
    graph = FakeGraphStore(store)
    graph.put_edges(REFUNDS.id, [
        Edge(kind="depends_on", subject_entry_id=REFUNDS.id, object_entry_id=GLOSSARY.id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="mentions", subject_entry_id=ONBOARDING.id, object_entry_id=REFUNDS.id,
             prov_entry_id=REFUNDS.id),
    ])
    catalog = SearchCatalog(store, FakeClock(NOW), graph=graph)
    relations = catalog.execute(["refund"]).relations
    # Each edge appears once, anchored at whichever hit the scan reached
    # first; the other side is named by id and title, and nothing else --
    # no content, no claim excerpt (FR-SRCH-14).
    pairs = {(r.kind, frozenset((r.hit, r.other["id"]))): r for r in relations}
    assert len(relations) == 2
    depends = pairs[("depends_on", frozenset((REFUNDS.id, GLOSSARY.id)))]
    assert set(depends.other) == {"id", "title"} and depends.other["title"]
    mentions = pairs[("mentions", frozenset((REFUNDS.id, ONBOARDING.id)))]
    assert mentions.other["title"] == {"en": "Onboarding"}
    # Without a graph store wired, the signal is simply absent.
    assert plain.execute(["refund"]).relations == ()


def test_the_relations_signal_is_capped_deduplicated_and_rank_ordered(search):
    # Covers: FR-SRCH-14
    store, _ = search
    extras = {}
    for n in (4, 5):
        extras[n] = Entry(
            id=f"confluence-eng:{n}",
            type=EntryType.DOC,
            title={"en": f"Extra {n}"},
            keywords=(f"term{n}",),
            location=Location(kind="confluence", ref={"page_id": str(n)}, url=f"https://wiki/{n}"),
            source_id="confluence-eng",
            last_seen_at=NOW - timedelta(hours=1),
        )
        store.upsert(extras[n])
    graph = FakeGraphStore(store)
    graph.put_edges(REFUNDS.id, [
        Edge(kind="depends_on", subject_entry_id=REFUNDS.id, object_entry_id=ONBOARDING.id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="depends_on", subject_entry_id=REFUNDS.id, object_entry_id=GLOSSARY.id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="depends_on", subject_entry_id=REFUNDS.id, object_entry_id=extras[4].id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="mentions", subject_entry_id=REFUNDS.id, object_entry_id=extras[5].id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="owns", subject_entry_id=GLOSSARY.id, object_entry_id=ONBOARDING.id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="owns", subject_entry_id=GLOSSARY.id, object_entry_id=extras[4].id,
             prov_entry_id=REFUNDS.id),
        Edge(kind="owns", subject_entry_id=GLOSSARY.id, object_entry_id=extras[5].id,
             prov_entry_id=REFUNDS.id),
    ])
    catalog = SearchCatalog(store, FakeClock(NOW), graph=graph)
    result = catalog.execute(["refund"])
    # "refund" hits REFUNDS and GLOSSARY, and their neighbourhoods hold more
    # edges than the signal may carry: the cap is the promise, not a suggestion.
    assert len(result.relations) == 5
    assert result.relations[0].hit == result.hits[0].entry.id, "rank order: the top hit's edges first"
    # An edge touching two hits appears once, anchored at the higher-ranked one.
    keys = [
        (r.kind, r.hit if r.direction == "out" else r.other["id"],
         r.hit if r.direction == "in" else r.other["id"])
        for r in result.relations
    ]
    assert len(keys) == len(set(keys))
    # Every other side carries a title, whether it was a hit or fetched for it.
    assert all(r.other["title"] for r in result.relations)
