"""The entity hub over the port: facets, fetch hints, counts, the sampled
listing, and the fail-closed visibility rule (FR-GRP-01…07, NFR-GRP-01)."""

from __future__ import annotations

import inspect
from datetime import datetime, timezone

from kb.application.use_cases.entity_hub import FACET_SAMPLE, EntityHub
from kb.domain.entry import Entry, EntryType, Location, fetch_hint_for
from kb.domain.text import normalize
from kb.domain.visibility import Caller, SourceAccess
from tests.application.fakes import FakeEntryStore

PROJECT_X = Entry(
    id="confluence-eng:10",
    type=EntryType.DOC,
    title={"en": "Project X -- Product Overview"},
    summary={"en": "What Project X is."},
    keywords=("project x", "gateway"),
    aliases=("projx",),
    location=Location(kind="confluence", ref={"page_id": "10"}, url="https://wiki/10"),
    source_id="confluence-eng",
    owner_team="payments",
)
PROJECT_X_TICKET = Entry(
    id="jira-eng:PROJX-1",
    type=EntryType.DOC,
    title={"en": "PROJX-1 Set up the gateway"},
    keywords=("project x",),
    location=Location(kind="jira", ref={"issue_key": "PROJX-1"}, url="https://jira/PROJX-1"),
    source_id="jira-eng",
)
UNRELATED = Entry(
    id="confluence-eng:11",
    type=EntryType.DOC,
    title={"en": "Onboarding guide"},
    location=Location(kind="confluence", ref={"page_id": "11"}, url="https://wiki/11"),
    source_id="confluence-eng",
)


def _hub(**entries) -> tuple[FakeEntryStore, EntityHub]:
    store = FakeEntryStore()
    for entry in entries.values() or (PROJECT_X, PROJECT_X_TICKET, UNRELATED):
        store.upsert(entry)
    return store, EntityHub(store)


def test_the_hub_waits_on_nothing_but_the_catalog_database():
    # Covers: FR-GRP-04, NFR-GRP-01
    # The structural proof: the use case's only dependency is the store.
    # No summarizer, no graph store, no network -- search's guarantee.
    parameters = set(inspect.signature(EntityHub.__init__).parameters)
    assert parameters == {"self", "store"}


def test_a_question_resolves_to_one_hub_grouped_by_source_and_team():
    # Covers: FR-GRP-01, FR-GRP-06
    _, hub = _hub()
    result = hub.execute("project x")
    assert result is not None
    assert result.name == "project x"
    assert result.normalized == normalize("project x")
    # Two sources describe Project X: one facet each, grouped by source+team.
    assert result.source_count == 2
    assert {(f.source_id, f.owner_team) for f in result.facets} == {
        ("confluence-eng", "payments"),
        ("jira-eng", None),
    }
    assert result.entry_count == 2
    confluence = next(f for f in result.facets if f.source_id == "confluence-eng")
    assert confluence.entry_count == 1


def test_an_alias_resolves_to_the_same_hub_as_the_name():
    # Covers: FR-GRP-01
    _, hub = _hub()
    by_name = hub.execute("project x")
    by_alias = hub.execute("projx")
    assert by_alias is not None
    # "projx" is a whole word of the ticket's title too, so the alias can
    # reach more than the name does -- both hubs carry the page, though.
    def ids(result):
        return {e.id for f in result.facets for e in f.entries}

    assert PROJECT_X.id in ids(by_name)
    assert PROJECT_X.id in ids(by_alias)
    # The hub reports the other names the thing answers to.
    assert "projx" in by_name.aliases


def test_every_facet_entry_carries_the_search_fetch_contract():
    # Covers: FR-GRP-02
    _, hub = _hub()
    result = hub.execute("project x")
    for facet in result.facets:
        for entry in facet.entries:
            original = next(
                e for e in (PROJECT_X, PROJECT_X_TICKET) if e.id == entry.id
            )
            assert entry.fetch == fetch_hint_for(
                original.id, original.location, has_content=False
            )


def test_an_unknown_entity_reads_as_not_found():
    # Covers: FR-GRP-01
    _, hub = _hub()
    assert hub.execute("no such thing anywhere") is None


def test_an_empty_question_reads_as_not_found():
    # Covers: FR-GRP-01
    _, hub = _hub()
    assert hub.execute("   ") is None


def test_an_entity_in_an_invisible_source_reads_as_not_found():
    # Covers: FR-GRP-05
    # Fail closed: the same None an unknown entity gets -- the caller cannot
    # tell "hidden" from "never existed".
    store, hub = _hub()
    store.apply_visibility(
        {"confluence-eng": SourceAccess(groups={"eng"}), "jira-eng": SourceAccess()},
        at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    anonymous = hub.execute("project x", caller=Caller.anonymous())
    assert anonymous is not None  # jira-eng is unrestricted, so the hub lives
    assert all(f.source_id == "jira-eng" for f in anonymous.facets)

    store.visibility["jira-eng"] = SourceAccess(groups={"eng"})
    assert hub.execute("project x", caller=Caller.anonymous()) is None
    # …and that is the identical answer a nonexistent entity gets.
    assert hub.execute("no such thing anywhere", caller=Caller.anonymous()) is None


def test_an_operator_sees_every_source():
    # Covers: FR-GRP-05
    store, hub = _hub()
    store.apply_visibility(
        {"confluence-eng": SourceAccess(groups={"eng"}), "jira-eng": SourceAccess(groups={"eng"})},
        at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    result = hub.execute("project x", caller=Caller.operator_tool())
    assert result is not None
    assert result.source_count == 2
    assert hub.execute("project x", caller=Caller.anonymous()) is None


def test_facets_carry_counts_so_a_thin_facet_can_be_weighed():
    # Covers: FR-GRP-06
    _, hub = _hub()
    result = hub.execute("project x")
    for facet in result.facets:
        assert facet.entry_count == len(facet.entries)
    assert result.entry_count == sum(f.entry_count for f in result.facets)


def test_a_common_name_samples_its_facets_and_says_so():
    # Covers: FR-GRP-07
    # Eight pages share the keyword "project x" in one source: the hub
    # samples the facet, keeps the true count, and flags the sample --
    # an orientation call must not cost a catalogue listing.
    pages = tuple(
        Entry(
            id=f"confluence-eng:{20 + n}",
            type=EntryType.DOC,
            title={"en": f"Project X page {n}"},
            keywords=("project x",),
            location=Location(
                kind="confluence", ref={"page_id": str(20 + n)}, url=f"https://wiki/{20 + n}"
            ),
            source_id="confluence-eng",
        )
        for n in range(8)
    )
    _, hub = _hub(**{p.id: p for p in pages})
    result = hub.execute("project x")
    assert result is not None
    facet = next(f for f in result.facets if f.source_id == "confluence-eng")
    assert facet.entry_count == 8  # the truth, not the sample
    assert len(facet.entries) == FACET_SAMPLE
    assert result.truncated is True
    # The model can ask for more; the pool is the ceiling.
    bigger = hub.execute("project x", limit=8)
    assert len(next(f for f in bigger.facets if f.source_id == "confluence-eng").entries) == 8
    assert bigger.truncated is False
    # A small hub is not truncated: count and sample agree.
    small = _hub()[1].execute("project x")
    assert small.truncated is False