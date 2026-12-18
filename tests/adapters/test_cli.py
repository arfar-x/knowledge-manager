"""The CLI's contract, which scripts and humans both depend on: one JSON
document on stdout, exit 0 for anything handled.

Wired against the in-memory fakes, so these run without a database -- the
Postgres-backed behavior is tested in tests/integration/.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from kb.adapters.inbound import cli
from kb.application.use_cases.get_entry import GetEntry
from kb.application.use_cases.search_catalog import SearchCatalog
from kb.config import Settings
from kb.domain.entry import Entry, EntryType, Location
from kb.domain.merge import Override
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
    keywords=("refund", "retry"),
    tags=("payments",),
    owner_team="payments",
    location=Location(kind="confluence", ref={"page_id": "1"}, url="https://wiki/1"),
    source_id="confluence-eng",
    last_seen_at=NOW - timedelta(hours=1),
)


class FakeContainer:
    """What `container.build` would return, minus the database."""

    def __init__(self, store: FakeEntryStore) -> None:
        clock = FakeClock(NOW)
        self.settings = Settings(database_url="postgresql://fake/kb")
        self.store = store
        self.search = SearchCatalog(store, clock)
        self.get_entry = GetEntry(store, clock)
        self.graph = FakeGraphStore(store)
        self.code_graph = FakeCodeGraphStore(store)
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def wired(monkeypatch):
    store = FakeEntryStore()
    store.upsert(REFUNDS)
    container = FakeContainer(store)

    # Extra fake-store behavior the CLI reaches for, which the use cases don't.
    store.top_misses = lambda *, limit=20: [{"query": "hiring plan", "times": 3, "last_seen": NOW}]
    store.status = lambda: {"entries": {"live": 1}}
    store.migrate = lambda: []

    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/kb")
    monkeypatch.setattr("kb.container.build", lambda settings=None: container)
    return container


def run(capsys, *argv) -> dict:
    # Covers: FR-CLI-01
    exit_code = cli.main(list(argv))
    stdout = capsys.readouterr().out
    assert exit_code == 0, "a handled outcome must exit 0"
    assert stdout.count("\n") == 1, "exactly one JSON document, one line"
    return json.loads(stdout)


def test_search_prints_hits_with_the_next_call_to_make(wired, capsys):
    # Covers: FR-CLI-02, FR-ENT-09
    payload = run(capsys, "search", "--query", "refund retries", "--query", "بازپرداخت")
    assert [hit["id"] for hit in payload["hits"]] == [REFUNDS.id]
    assert payload["hits"][0]["fetch"] == {"tool": "confluence_get_page", "args": {"page_id": "1"}}
    assert payload["queries"] == ["refund retries", "بازپرداخت"]


def test_search_filters_and_limit_reach_the_use_case(wired, capsys):
    # Covers: FR-CLI-02
    assert run(capsys, "search", "--query", "refund", "--type", "term")["hits"] == []
    assert run(capsys, "search", "--query", "refund", "--tag", "payments")["hits"] != []
    assert len(run(capsys, "search", "--query", "refund", "--limit", "1")["hits"]) == 1


def test_get_returns_one_entry_and_reports_a_missing_id(wired, capsys):
    # Covers: FR-CLI-02, FR-CLI-03
    payload = run(capsys, "get", "--id", REFUNDS.id)
    assert payload["entry"]["id"] == REFUNDS.id
    assert payload["stale"] is False

    missing = run(capsys, "get", "--id", "nope")
    assert missing["error"]["type"] == "not_found"


def test_override_set_and_clear(wired, capsys):
    # Covers: FR-CLI-02
    payload = run(capsys, "override", "set", "--id", REFUNDS.id,
                  "--summary", "en=Mine", "--exclude", "--note", "duplicate")
    assert payload["override"]["summary"] == {"en": "Mine"}
    assert wired.store.get_override(REFUNDS.id).exclude is True
    assert run(capsys, "search", "--query", "refund")["hits"] == []

    wired.store.clear_override = lambda entry_id: wired.store.overrides.pop(entry_id, None)
    assert run(capsys, "override", "clear", "--id", REFUNDS.id) == {"cleared": REFUNDS.id}


def test_a_malformed_localized_argument_is_reported_not_raised(wired, capsys):
    # Covers: FR-CLI-03
    payload = run(capsys, "override", "set", "--id", REFUNDS.id, "--summary", "no-language-prefix")
    assert payload["error"]["type"] == "bad_argument"
    assert "LANG=TEXT" in payload["error"]["message"]


def test_gaps_and_status_answer_is_this_thing_working(wired, capsys):
    # Covers: FR-CLI-04
    assert run(capsys, "gaps")["gaps"][0]["query"] == "hiring plan"
    assert run(capsys, "status")["entries"]["live"] == 1


def test_an_unset_setting_is_reported_with_the_variable_named(monkeypatch, capsys):
    # Covers: FR-CLI-03
    monkeypatch.delenv("DATABASE_URL", raising=False)
    payload = run(capsys, "status")
    assert payload["error"] == {
        "type": "missing_setting",
        "message": "DATABASE_URL is not set",
        "variable": "DATABASE_URL",
    }


def test_an_unreachable_database_is_reported_not_traced(monkeypatch, capsys):
    # Covers: FR-CLI-03
    monkeypatch.setenv("DATABASE_URL", "postgresql://nowhere/kb")

    def explode(settings=None):
        raise OSError("connection refused")

    monkeypatch.setattr("kb.container.build", explode)
    payload = run(capsys, "status")
    assert payload["error"]["type"] == "database_unavailable"
    assert "connection refused" in payload["error"]["message"]


def test_the_connection_is_closed_even_when_a_command_reports_an_error(wired, capsys):
    run(capsys, "get", "--id", "nope")
    assert wired.closed is True


def test_persian_output_is_not_escaped(wired, capsys):
    # A catalog people read in a terminal has to be readable there.
    cli.main(["search", "--query", "refund"])
    assert "تطبیق" in capsys.readouterr().out


ZONES = ["UTC", "America/New_York", "Europe/Berlin", "Asia/Tokyo", "Australia/Lord_Howe", "Pacific/Auckland"]


@pytest.mark.parametrize("name", ZONES)
def test_the_clock_runs_in_the_configured_timezone(name):
    # Covers: FR-SCH-06
    from zoneinfo import ZoneInfo

    from kb.application.ports.clock import SystemClock
    from kb.config import Settings

    settings = Settings(database_url="postgresql://x/y", timezone=name)
    now = SystemClock(settings.tzinfo).now()
    expected = datetime.now(ZoneInfo(name)).utcoffset()
    # Compared as an offset, not as an object: DST may differ by a second's race
    # at a boundary, but never by an hour.
    assert abs(now.utcoffset() - expected) < timedelta(minutes=1)
    assert now.tzinfo is settings.tzinfo


def test_the_default_timezone_is_utc():
    # Covers: FR-SCH-06
    # A deployment that says nothing gets something unambiguous rather than the
    # container's accidental local time.
    from kb.config import Settings

    assert Settings(database_url="postgresql://x/y").tzinfo is timezone.utc


def test_an_unknown_timezone_fails_at_startup_with_the_name_that_was_wrong():
    # Covers: FR-SCH-06
    from pydantic import ValidationError as _VE

    from kb.config import Settings

    with pytest.raises(_VE) as excinfo:
        Settings(database_url="postgresql://x/y", timezone="Mars/Olympus")
    assert "Mars/Olympus" in str(excinfo.value) and "IANA" in str(excinfo.value)


def test_check_reports_each_dependency_and_which_one_is_not_ready(wired, capsys, monkeypatch):
    # Covers: FR-CLI-05
    # Each of these fails quietly otherwise: no summarizer means undescribed
    # entries, an unreadable source config means a scheduler that logs and
    # sleeps.
    import pathlib

    sources = pathlib.Path(wired.settings.sources_file)

    payload = run(capsys, "check")

    assert payload["ready"] is False
    assert payload["checks"]["database"]["ok"] is True
    summarizer = payload["checks"]["summarizer"]
    assert summarizer["ok"] is False
    assert "OPENAI_BASE_URL" in summarizer["error"]
    assert "undescribed" in summarizer["consequence"]
    assert payload["checks"]["sources"]["ok"] is False
    del sources


def test_check_reports_a_database_that_is_down_rather_than_raising(wired, capsys):
    # Covers: FR-CLI-05
    def explode():
        raise OSError("connection refused")

    wired.store.status = explode
    payload = run(capsys, "check")
    assert payload["checks"]["database"] == {"ok": False, "error": "connection refused"}


def test_check_probes_the_summarizer_when_one_is_configured(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-CLI-05, FR-CFG-08
    from kb.config import Settings

    wired.settings = Settings(
        database_url="postgresql://fake/kb",
        summarizer_url="https://llm.internal/v1",
        summarizer_model="a-model",
        summarizer_api_key="k",
        sources_file=str(tmp_path / "absent.yaml"),
    )
    monkeypatch.setattr(
        "kb.container.build_summarizer",
        lambda settings: type("S", (), {"check": lambda self: {"ok": True, "models": ["a-model"], "model_served": True}})(),
    )

    payload = run(capsys, "check")

    assert payload["checks"]["summarizer"]["ok"] is True
    assert payload["checks"]["summarizer"]["authenticated"] is True
    assert payload["checks"]["sources"]["ok"] is False, "the file does not exist"


def test_sync_refuses_to_run_when_the_summarizer_fails_its_check(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-CFG-09
    # An endpoint that answers /models but doesn't actually honor
    # response_format/system would otherwise only be caught after a run
    # catalogued every document undescribed. This proves the gate fires
    # before the source is even looked up (approved.yaml here has none) --
    # a source-lookup error would mean the gate never ran at all.
    from kb.config import Settings

    sources_file = tmp_path / "sources.yaml"
    sources_file.write_text("approved: true\nsources: []\n")
    wired.settings = Settings(
        database_url="postgresql://fake/kb",
        summarizer_url="https://llm.internal/v1",
        summarizer_model="a-model",
        sources_file=str(sources_file),
    )
    monkeypatch.setattr(
        "kb.container.build_summarizer",
        lambda settings: type(
            "S", (), {"check": lambda self: {"ok": False, "error": "ignored the system role"}}
        )(),
    )

    payload = run(capsys, "sync", "--source", "whatever")

    assert payload["error"]["type"] == "summarizer_incapable"
    assert payload["error"]["detail"]["error"] == "ignored the system role"


def test_a_dry_run_sync_does_not_gate_on_the_summarizer(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-CFG-09
    # --dry-run promises no model calls; the gate is itself a model call, so
    # it must not run either. Reaches unknown_source instead, proving the
    # summarizer was never even asked.
    from kb.config import Settings

    sources_file = tmp_path / "sources.yaml"
    sources_file.write_text("approved: true\nsources: []\n")
    wired.settings = Settings(
        database_url="postgresql://fake/kb",
        summarizer_url="https://llm.internal/v1",
        summarizer_model="a-model",
        sources_file=str(sources_file),
    )

    def explode(settings):
        raise AssertionError("the summarizer must not be built for a dry run")

    monkeypatch.setattr("kb.container.build_summarizer", explode)

    payload = run(capsys, "sync", "--source", "whatever", "--dry-run")

    assert payload["error"]["type"] == "unknown_source"


def _syncing(wired, monkeypatch, tmp_path, documents, *, fail=None):
    """The CLI wired to sync a fake source into the fake store."""
    from kb.application.ports.knowledge_source import SourceDocument  # noqa: F401
    from kb.application.use_cases.reconcile_document import ReconcileDocument
    from kb.application.use_cases.sync_source import SyncSource
    from tests.application.fakes import FakeKnowledgeSource, FakeRunLog, FakeSummarizer

    sources_file = tmp_path / "kb-sources.yaml"
    sources_file.write_text(
        "approved: true\nsources:\n  - {id: confluence-eng, kind: confluence, enabled: true, spaces: [ENG]}\n"
    )
    wired.settings = Settings(database_url="postgresql://fake/kb", sources_file=str(sources_file))
    wired.clock = FakeClock(NOW)
    wired.runs = FakeRunLog()
    reconcile = ReconcileDocument(wired.store, FakeSummarizer(), wired.clock)
    wired.sync = SyncSource(wired.store, reconcile, wired.clock)

    def build_source(config, env=None):
        if fail:
            raise fail
        return FakeKnowledgeSource("confluence-eng", documents, checkpoint="cp")

    monkeypatch.setattr("kb.adapters.outbound.source_factory.build_source", build_source)
    return wired


def _page(external_id="42"):
    from kb.application.ports.knowledge_source import SourceDocument

    return SourceDocument(
        source_id="confluence-eng", external_id=external_id, title="Page", body="b",
        location=Location(kind="confluence", ref={"page_id": external_id}, url="https://wiki/1"),
        version="1",
    )


def test_a_cli_sync_leaves_the_same_record_as_a_scheduled_one(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-CLI-06
    from kb.domain.runs import RunStatus, Trigger

    _syncing(wired, monkeypatch, tmp_path, [_page()])
    payload = run(capsys, "sync", "--source", "confluence-eng", "--mode", "full", "--force")

    assert payload["created"] == 1
    [recorded] = wired.runs.runs
    assert recorded.triggered_by is Trigger.CLI and recorded.status is RunStatus.SUCCESS
    assert (recorded.mode, recorded.forced, recorded.dry_run) == ("full", True, False)
    assert recorded.created == 1 and recorded.checkpoint == "cp"
    assert recorded.finished_at is not None


def test_a_cli_dry_run_is_recorded_as_one(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-CLI-06
    _syncing(wired, monkeypatch, tmp_path, [_page()])
    run(capsys, "sync", "--source", "confluence-eng", "--dry-run")
    [recorded] = wired.runs.runs
    assert recorded.dry_run is True and recorded.created == 0 and recorded.seen == 1


def test_a_cli_sync_that_fails_is_recorded_with_its_error(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-CLI-06
    from kb.domain.runs import RunStatus

    _syncing(wired, monkeypatch, tmp_path, [_page()])
    wired.sync.execute = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("wiki is down"))

    payload = run(capsys, "sync", "--source", "confluence-eng")

    assert payload["error"]["type"] == "source_unavailable"
    [recorded] = wired.runs.runs
    assert recorded.status is RunStatus.ERROR and recorded.error == "wiki is down"


def test_a_cli_sync_hands_the_source_vocabulary_to_the_funnel(wired, capsys, monkeypatch, tmp_path):
    # Covers: FR-REL-01
    # The vocabulary travels with the source config into the sync; without
    # this the extractor is never run for a source that configured one.
    from kb.domain.graph import Vocabulary

    _syncing(wired, monkeypatch, tmp_path, [_page()])
    (tmp_path / "kb-sources.yaml").write_text(
        "approved: true\nsources:\n  - {id: confluence-eng, kind: confluence, enabled: true,"
        " spaces: [ENG], graph: {kinds: [depends_on], entity_types: [system]}}\n"
    )
    real_execute = wired.sync.execute
    seen: dict = {}

    def recording(*args, **kwargs):
        seen.update(kwargs)
        return real_execute(*args, **kwargs)

    wired.sync.execute = recording
    run(capsys, "sync", "--source", "confluence-eng")

    assert seen["vocabulary"] == Vocabulary(kinds=("depends_on",), entity_types=("system",))


def test_graph_rebuild_restores_the_edge_layer_and_reports_what_it_skipped(wired, capsys):
    # Covers: FR-REL-04
    from kb.domain.graph import Edge, Extraction

    ledger = Entry(
        id="confluence-eng:2",
        type=EntryType.DOC,
        title={"en": "Refund ledger"},
        location=Location(kind="confluence", ref={"page_id": "2"}, url="https://wiki/2"),
        source_id="confluence-eng",
        content_hash="h1",
        last_seen_at=NOW,
    )
    wired.store.upsert(ledger)
    claim = Edge(
        kind="depends_on",
        subject_entry_id=ledger.id,
        object_entry_id=REFUNDS.id,
        prov_entry_id=ledger.id,
        prov_position=1,
    )
    wired.graph.put_extraction(
        Extraction(
            entry_id=ledger.id, content_hash="h1", vocab_version="v1", triples=(claim,)
        )
    )
    wired.graph.put_edges(ledger.id, ())  # the edge layer is wiped…

    payload = run(capsys, "graph", "rebuild")

    assert payload == {"rebuilt": {"entries": 1, "edges": 1, "skipped": 0}}
    # …and comes back: the claim is served from the rebuilt edge.
    from kb.domain.visibility import Caller

    (neighbor,) = wired.graph.neighbors(
        REFUNDS.id, limit=10, caller=Caller.operator_tool()
    )
    assert neighbor.edge == claim


def test_code_rebuild_restores_the_code_layer_and_reports_what_it_skipped(wired, capsys):
    # Covers: FR-CGR-05
    # The ops path after a migration or an extraction change: the layer is
    # recomputed from the stored maps, in one transaction, and the report says
    # what came back and what no longer validates.
    from kb.domain.code_graph import CodeMapDraft, CodeNodeDraft, Evidence

    wired.code_graph.replace_map(
        "git-src", "org/a", commit="ca1",
        draft=CodeMapDraft(
            commit="ca1",
            nodes=(
                CodeNodeDraft(
                    node_key="f1", kind="function", label="f1()",
                    evidence=Evidence(file="a.py", line=1, blob="b" * 40),
                ),
            ),
        ),
    )
    wired.code_graph.nodes = []  # the code layer is wiped…

    payload = run(capsys, "code", "rebuild")

    assert payload == {"rebuilt": {"projects": 1, "nodes": 1, "edges": 0, "skipped": 0}}
    # …and comes back: the node is restored from the stored map.
    assert [n.node_key for n in wired.code_graph.nodes] == ["f1"]
