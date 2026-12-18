"""The indexing run, proven on the fakes: an unchanged commit costs nothing,
a new commit replaces the project's rows, one repository's failure is recorded
and skipped, and every repository anchors exactly one `system` entry through
the write funnel (FR-CGR-01, FR-SYS-01/02, NFR-CRF-02)."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from kb.adapters.outbound.fixed_summarizer import CarriedDraftSummarizer
from kb.application.use_cases.entity_hub import EntityHub
from kb.application.use_cases.index_repositories import (
    IndexedProject,
    IndexRepositories,
)
from kb.application.use_cases.reconcile_document import ReconcileDocument
from kb.domain.code_graph import (
    CodeEdgeDraft,
    CodeMapDraft,
    CodeNodeDraft,
    Confidence,
    Evidence,
    UrlRef,
)
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.identity import entry_id_for
from tests.application.fakes import (
    FakeClock,
    FakeCodeExtractor,
    FakeCodeGateway,
    FakeCodeGraphStore,
    FakeEntryStore,
)


def ev(file: str = "a.py", line: int = 1) -> Evidence:
    return Evidence(file=file, line=line, blob="b" * 40)


def node(key: str, kind: str = "function", label: str | None = None) -> CodeNodeDraft:
    return CodeNodeDraft(
        node_key=key, kind=kind, label=label if label is not None else f"{key}()",
        evidence=ev(),
    )


def draft(commit: str, *, nodes=(), edges=(), url_refs=()) -> CodeMapDraft:
    return CodeMapDraft(commit=commit, nodes=nodes, edges=edges, url_refs=url_refs)


def project(path: str, *, source: str = "git-src") -> IndexedProject:
    return IndexedProject(
        source_id=source,
        project_path=path,
        ref=None,
        url=f"https://git.example.com/{path}",
        location_kind="gitlab",
    )


@pytest.fixture
def s() -> SimpleNamespace:
    entries = FakeEntryStore()
    clock = FakeClock(datetime(2026, 12, 18, 12, 0, 0))
    # The same funnel and the same carried-draft summarizer the container wires.
    reconcile = ReconcileDocument(entries, CarriedDraftSummarizer(), clock)
    gateway = FakeCodeGateway()
    extractor = FakeCodeExtractor()
    store = FakeCodeGraphStore(entries)
    return SimpleNamespace(
        entries=entries,
        clock=clock,
        gateway=gateway,
        extractor=extractor,
        store=store,
        use_case=IndexRepositories(gateway, extractor, store, reconcile, clock),
    )


# -- FR-CGR-01: keyed by the commit, unchanged costs nothing -------------------


def test_an_unchanged_commit_costs_no_fetch_no_extraction_no_rewrite(s):
    # Covers: FR-CGR-01
    s.gateway.heads["org/a"] = "ca1"
    s.gateway.archives[("org/a", "ca1")] = b"tar"
    s.extractor.drafts["org/a"] = draft("ca1", nodes=(node("f1"),))

    first = s.use_case.execute([project("org/a")], heads={"org/a": "ca1"})
    assert (first.indexed, first.failed) == (1, ())
    assert s.store.replaced == [("git-src", "org/a")]

    # Reset the observation points: the second run must touch nothing.
    s.gateway.fetches.clear()
    s.extractor.calls.clear()
    s.store.replaced.clear()
    s.store.graph_writes.clear()

    second = s.use_case.execute([project("org/a")], heads={"org/a": "ca1"})
    assert (second.skipped, second.indexed) == (1, 0)
    assert s.gateway.fetches == []      # no head fetch, no archive
    assert s.extractor.calls == []      # no extraction
    assert s.store.replaced == []       # no map rewrite
    assert s.store.graph_writes == []   # no row rewrite


def test_a_new_commit_replaces_the_map_and_the_graph_rows(s):
    s.gateway.heads["org/a"] = "ca1"
    s.gateway.archives[("org/a", "ca1")] = b"t1"
    s.gateway.archives[("org/a", "ca2")] = b"t2"
    s.extractor.drafts["org/a"] = draft("ca1", nodes=(node("old"),))
    s.use_case.execute([project("org/a")], heads={"org/a": "ca1"})
    assert {n.node_key for n in s.store.nodes} == {"old"}

    s.extractor.drafts["org/a"] = draft("ca2", nodes=(node("new", "endpoint", "/v1/x"),))
    report = s.use_case.execute([project("org/a")], heads={"org/a": "ca2"})

    assert report.indexed == 1
    assert s.extractor.calls[-1] == ("org/a", "ca2")
    assert s.store.get_map_commit("git-src", "org/a") == "ca2"
    assert {n.node_key for n in s.store.nodes} == {"new"}  # wholesale replacement


def test_a_draft_keyed_at_another_commit_is_rejected_not_stored(s):
    s.gateway.heads["org/a"] = "ca1"
    s.gateway.archives[("org/a", "ca1")] = b"t"
    # The extractor hands back a draft keyed at a different commit.
    s.extractor.drafts["org/a"] = draft("OTHER", nodes=(node("f1"),))
    report = s.use_case.execute([project("org/a")], heads={"org/a": "ca1"})
    assert report.indexed == 0
    assert len(report.failed) == 1 and "org/a" in report.failed[0]
    assert s.store.get_map_commit("git-src", "org/a") is None


def test_the_checkpoint_is_the_head_source_and_the_gateway_the_fallback(s):
    # P-3: the run's checkpoint names the heads; a project it does not name
    # falls back to the gateway.
    s.gateway.heads["org/a"] = "cg1"
    s.gateway.heads["org/b"] = "cg1"
    s.gateway.archives[("org/a", "cg1")] = b"t"
    s.gateway.archives[("org/b", "cg1")] = b"t"
    s.extractor.drafts["org/a"] = draft("cg1", nodes=(node("f"),))
    s.extractor.drafts["org/b"] = draft("cg1", nodes=(node("f"),))

    report = s.use_case.execute(
        [project("org/a"), project("org/b")], heads={"org/a": "cg1"}
    )
    # org/a took the checkpoint; org/b asked the gateway.
    assert ("org/a", None) not in s.gateway.fetches
    assert ("org/b", None) in s.gateway.fetches
    assert report.indexed == 2


def test_a_repository_with_no_commits_is_skipped(s):
    s.gateway.heads["org/a"] = None  # an empty repository
    report = s.use_case.execute([project("org/a")], heads=None)
    assert report.skipped == 1 and report.indexed == 0 and report.failed == ()


# -- one failure is one repository's problem -----------------------------------


def test_one_repository_failing_does_not_end_the_run(s):
    s.gateway.heads.update({"org/a": "ca1", "org/b": "cb1"})
    s.gateway.archives[("org/a", "ca1")] = b"ta"
    s.gateway.archives[("org/b", "cb1")] = b"tb"
    s.extractor.drafts["org/a"] = draft("ca1", nodes=(node("f"),))
    s.extractor.drafts["org/b"] = draft("cb1", nodes=(node("f"),))
    s.gateway.fail_for.add("org/b")

    report = s.use_case.execute(
        [project("org/a"), project("org/b")], heads={"org/a": "ca1", "org/b": "cb1"}
    )
    assert report.indexed == 1
    assert len(report.failed) == 1 and report.failed[0].startswith("org/b")
    assert s.store.get_map_commit("git-src", "org/a") == "ca1"


def test_an_extraction_failure_is_recorded_per_repository(s):
    s.gateway.heads["org/a"] = "ca1"
    s.gateway.archives[("org/a", "ca1")] = b"t"
    s.extractor.fail_for.add("org/a")
    report = s.use_case.execute([project("org/a")], heads={"org/a": "ca1"})
    assert report.indexed == 0 and len(report.failed) == 1
    assert "org/a" in report.failed[0]
    # The anchor still landed: the entry points at the real repository
    # whether or not this run could read its code (FR-SYS-01).
    assert s.entries.get(entry_id_for("git-src", "org/a")) is not None


# -- FR-SYS-01/02: one system entry per repository, through the funnel ---------


def test_every_repository_anchors_exactly_one_system_entry(s):
    # Covers: FR-SYS-01
    s.gateway.heads.update({"org/a": "ca1", "org/b": "cb1"})
    s.gateway.archives[("org/a", "ca1")] = b"ta"
    s.gateway.archives[("org/b", "cb1")] = b"tb"
    s.extractor.drafts["org/a"] = draft("ca1", nodes=(node("f"),))
    s.extractor.drafts["org/b"] = draft("cb1", nodes=(node("f"),))

    report = s.use_case.execute(
        [project("org/a"), project("org/b")], heads={"org/a": "ca1", "org/b": "cb1"}
    )
    assert report.systems == 2

    for path in ("org/a", "org/b"):
        entry = s.entries.get(entry_id_for("git-src", path))
        assert entry is not None
        assert entry.type is EntryType.SYSTEM
        assert entry.external_id == path
        assert entry.location.kind == "gitlab"
        assert entry.location.url == f"https://git.example.com/{path}"
        assert entry.title["und"] == path
        # The last path segment is an alias, so "repo-a" resolves (FR-SYS-02).
        assert path.rsplit("/", 1)[-1] in entry.aliases
    # Exactly one per repository: a second run does not duplicate.
    s.use_case.execute(
        [project("org/a"), project("org/b")], heads={"org/a": "ca1", "org/b": "cb1"}
    )
    system_ids = [
        e.id for e in s.entries.entries.values() if e.type is EntryType.SYSTEM
    ]
    assert len(system_ids) == 2


def test_a_question_about_the_project_resolves_to_its_entry(s):
    # Covers: FR-SYS-02
    s.gateway.heads["org/repo-a"] = "ca1"
    s.gateway.archives[("org/repo-a", "ca1")] = b"t"
    s.extractor.drafts["org/repo-a"] = draft("ca1", nodes=(node("f"),))
    s.use_case.execute([project("org/repo-a")], heads={"org/repo-a": "ca1"})

    hub = EntityHub(s.entries)
    result = hub.execute("repo-a")  # the alias, not the full path
    assert result is not None
    assert result.entry_count == 1
    assert {e.id for f in result.facets for e in f.entries} == {
        entry_id_for("git-src", "org/repo-a")
    }


# -- NFR-CRF-02: cost follows repositories and commits, never the catalog ------


def test_extraction_cost_follows_the_repositories_not_the_catalog(s):
    # Covers: NFR-CRF-02
    def run() -> tuple[int, int]:
        s.gateway.fetches.clear()
        s.extractor.calls.clear()
        s.store.maps.clear()  # same starting state: the run extracts again
        s.use_case.execute([project("org/a")], heads={"org/a": "ca1"})
        return len(s.gateway.fetches), len(s.extractor.calls)

    s.gateway.heads["org/a"] = "ca1"
    s.gateway.archives[("org/a", "ca1")] = b"t"
    s.extractor.drafts["org/a"] = draft("ca1", nodes=(node("f"),))
    before = run()

    # A catalog a thousand entries deep changes nothing about the run's cost.
    for i in range(1000):
        s.entries.upsert(
            Entry(
                id=f"other:doc{i}",
                type=EntryType.DOC,
                title={"und": f"document {i}"},
                location=Location(kind="confluence", ref={"page_id": str(i)}),
                source_id="other",
            )
        )
    after = run()
    assert before == after
    assert before[0] > 0 and before[1] > 0  # and the run did happen


# -- the build path: cross-repo matching happens here (proven end to end in
# US2, when the recovery pass feeds it; the wiring is proven now) ---------------


def test_url_references_match_endpoints_at_build_time(s):
    s.gateway.heads.update({"org/a": "ca1", "org/b": "cb1"})
    s.gateway.archives[("org/a", "ca1")] = b"ta"
    s.gateway.archives[("org/b", "cb1")] = b"tb"
    s.extractor.drafts["org/a"] = draft(
        "ca1",
        nodes=(
            node("endpoint:/v1/x/list", "endpoint", "/v1/{id}/list"),
            node("handler", "function", "listResource()"),
        ),
        edges=(
            CodeEdgeDraft(
                relation="route", from_key="handler", to_key="endpoint:/v1/x/list",
                confidence=Confidence.EXTRACTED, evidence=ev("routes/api.php", 42),
            ),
        ),
    )
    s.extractor.drafts["org/b"] = draft(
        "cb1",
        nodes=(node("fn_x"), node("fn_y")),
        edges=(
            CodeEdgeDraft(
                relation="calls", from_key="fn_y", to_key="fn_x",
                confidence=Confidence.EXTRACTED, evidence=ev("web/page.ts", 3),
            ),
        ),
        url_refs=(
            UrlRef(
                value="/v1/${id}/list", node_key="fn_x", file="api/client.ts",
                line=7, blob="b" * 40,
            ),
        ),
    )

    s.use_case.execute(
        [project("org/a"), project("org/b")], heads={"org/a": "ca1", "org/b": "cb1"}
    )

    cross = [
        e for e in s.store.edges
        if e.project_path == "org/b" and e.to_project_path == "org/a"
    ]
    assert len(cross) == 1
    assert cross[0].from_key == "fn_x"
    assert cross[0].to_key == "endpoint:/v1/x/list"
    # Evidence rides the call site, in the calling repository.
    assert cross[0].evidence.file == "api/client.ts"
    assert cross[0].source_id == "git-src"
