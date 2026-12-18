"""The scheduler loop, driven one tick at a time.

`schedule.due()` already proves the cadence rules, so these are about what the
loop does with them: that it records runs, that one broken source doesn't take
down the rest, and that it survives a config file being edited underneath it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kb.adapters.inbound.scheduler import Scheduler
from kb.adapters.outbound.form_source import PresetSummarizer
from kb.application.use_cases.reconcile_document import ReconcileDocument
from kb.application.use_cases.schedule import JobKind
from kb.application.use_cases.sync_source import SyncSource
from kb.application.ports.knowledge_source import SourceDocument
from kb.domain.entry import EntryType, Location
from kb.domain.graph import Vocabulary
from kb.sources_config import GitLabProject
from kb.domain.code_graph import (
    CodeMapDraft,
    CodeNode,
    CodeNodeDraft,
    ContractGrade,
    DecisionAction,
    Evidence,
    FactDraft,
)
from kb.application.ports.sync_queue import RequestKind, RequestStatus, SyncRequest
from kb.domain.runs import INTERRUPTED, RunStatus, Trigger
from tests.application.fakes import (
    FakeClock,
    FakeCodeExtractor,
    FakeCodeGateway,
    FakeCodeGraphStore,
    FakeEntryStore,
    FakeFactPipeline,
    FakeFormRecords,
    FakeHeartbeats,
    FakeKnowledgeSource,
    FakeRunLog,
    FakeSummarizer,
    FakeSyncQueue,
)

NOON = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)

CONFIG = """
approved: true
defaults:
  mechanisms:
    incremental:  { enabled: true, every: 15m }
    full_scrape:  { enabled: false }
    lazy_refresh: { enabled: false }
sources:
  - id: confluence-eng
    kind: confluence
    enabled: true
    spaces: [ENG]
"""


def document(external_id: str = "1") -> SourceDocument:
    return SourceDocument(
        source_id="confluence-eng",
        external_id=external_id,
        title="A page",
        body="Body.",
        location=Location(kind="confluence", ref={"page_id": external_id}, url="https://wiki/1"),
        type=EntryType.DOC,
        version="1",
    )


class StubContainer:
    def __init__(self, store, clock, source=None, fail_with: Exception | None = None):
        self.store = store
        self.clock = clock
        self.runs = FakeRunLog()
        self.queue = FakeSyncQueue()
        self.heartbeats = FakeHeartbeats()
        self.reconcile = ReconcileDocument(store, PresetSummarizer(FakeSummarizer()), clock)
        self.sync = SyncSource(store, self.reconcile, clock)
        self.source = source or FakeKnowledgeSource("confluence-eng", [document()])
        self.fail_with = fail_with


@pytest.fixture()
def wired(tmp_path, monkeypatch):
    store, clock = FakeEntryStore(), FakeClock(NOON)
    container = StubContainer(store, clock)
    path = tmp_path / "sources.yaml"
    path.write_text(CONFIG, encoding="utf-8")

    def build_source(config, env=None):
        if container.fail_with:
            raise container.fail_with
        return container.source

    monkeypatch.setattr("kb.adapters.outbound.source_factory.build_source", build_source)
    store.runs = container.runs.runs  # the same list the scheduler writes to
    return container, store, Scheduler(container, sources_file=path), path


def test_a_tick_runs_what_is_due_and_nothing_else(wired):
    # Covers: FR-SCH-01
    container, store, scheduler, _ = wired

    jobs = scheduler.tick(NOON)

    assert [job.kind for job in jobs] == [JobKind.INCREMENTAL]
    assert len(store.entries) == 1


def test_a_scheduled_sync_hands_the_source_vocabulary_to_the_funnel(wired):
    # Covers: FR-REL-01
    # The vocabulary travels with the source config; without it a source
    # that configured one would still extract nothing.
    container, _, scheduler, path = wired
    path.write_text(
        CONFIG.replace(
            "spaces: [ENG]",
            "spaces: [ENG]\n    graph: {kinds: [depends_on], entity_types: [system]}",
        ),
        encoding="utf-8",
    )
    real_execute = container.sync.execute
    seen: dict = {}

    def recording(*args, **kwargs):
        seen.update(kwargs)
        return real_execute(*args, **kwargs)

    container.sync.execute = recording
    scheduler.tick(NOON)

    assert seen["vocabulary"] == Vocabulary(kinds=("depends_on",), entity_types=("system",))


def test_a_scheduled_sync_records_its_own_log_lines(wired):
    # Covers: FR-ADM-23
    # The run's log lives in its own record: start, one line per document,
    # the totals at the end -- what the console reads instead of stdout.
    container, _, scheduler, _ = wired

    scheduler.tick(NOON)

    lines = container.runs.run_lines(1)
    assert lines[0] == "start: incremental of confluence-eng"
    assert "#1 -- A page" in lines
    assert lines[-1].startswith("done: seen=1")


def test_a_lazy_refresh_carries_the_source_vocabulary(wired):
    # Covers: FR-REL-01
    # A refresh is a sync of one document: it must leave the same graph
    # layer behind that a scheduled sync would.
    container, store, scheduler, path = wired
    path.write_text(
        CONFIG.replace("lazy_refresh: { enabled: false }", "lazy_refresh: { enabled: true, every: 5m }")
              .replace(
            "spaces: [ENG]",
            "spaces: [ENG]\n    graph: {kinds: [depends_on], entity_types: [system]}",
        ),
        encoding="utf-8",
    )
    scheduler.tick(NOON)  # sync the document first, so the refresh has an entry
    store.queue_refresh("confluence-eng:1", at=NOON)

    real_execute = container.reconcile.execute
    seen: dict = {}

    def recording(doc, **kwargs):
        seen.update(kwargs)
        return real_execute(doc, **kwargs)

    container.reconcile.execute = recording
    scheduler.tick(NOON + timedelta(minutes=5))

    assert seen["vocabulary"] == Vocabulary(kinds=("depends_on",), entity_types=("system",))


def test_a_job_is_not_repeated_until_its_cadence_comes_round(wired):
    # Covers: FR-SCH-01
    _, _, scheduler, _ = wired
    scheduler.tick(NOON)

    assert scheduler.tick(NOON + timedelta(minutes=5)) == []
    assert scheduler.tick(NOON + timedelta(minutes=15)) != []


def test_every_run_is_recorded_with_its_counts(wired):
    # Covers: FR-SCH-04
    # Logs rotate; "was this working last week?" has to be answerable after.
    _, store, scheduler, _ = wired

    scheduler.tick(NOON)

    assert len(store.runs) == 1
    run = store.runs[0]
    assert run.source_id == "confluence-eng"
    assert run.mechanism == "incremental"
    assert run.created == 1
    assert run.error is None
    assert run.finished_at >= run.started_at


def test_a_source_that_fails_is_recorded_and_does_not_stop_the_scheduler(wired):
    # Covers: FR-SCH-03
    container, store, scheduler, _ = wired
    container.fail_with = RuntimeError("confluence is down")

    jobs = scheduler.tick(NOON)

    assert jobs, "the job still ran -- it just failed"
    assert store.runs[0].error == "confluence is down"
    # And the next cadence is attempted rather than the loop giving up.
    container.fail_with = None
    assert scheduler.tick(NOON + timedelta(minutes=15)) != []
    assert store.runs[1].error is None


def test_a_failing_source_is_not_retried_every_tick(wired):
    # Covers: FR-SCH-03
    # Retrying a broken source every ten seconds hammers it and buries every
    # other job's log line.
    container, store, scheduler, _ = wired
    container.fail_with = RuntimeError("down")

    scheduler.tick(NOON)
    scheduler.tick(NOON + timedelta(seconds=10))

    assert len(store.runs) == 1


def test_an_unreadable_config_skips_the_tick_instead_of_crashing(wired):
    # The normal case for this is a file being edited right now.
    _, store, scheduler, path = wired
    path.write_text("approved: true\nsources: [\n", encoding="utf-8")

    assert scheduler.tick(NOON) == []
    assert store.runs == []


def test_a_missing_config_file_is_survivable(tmp_path):
    store, clock = FakeEntryStore(), FakeClock(NOON)
    scheduler = Scheduler(StubContainer(store, clock), sources_file=tmp_path / "absent.yaml")
    assert scheduler.tick(NOON) == []


def test_a_config_with_syncing_switched_off_schedules_nothing(wired):
    # Covers: FR-CFG-05
    _, store, scheduler, path = wired
    path.write_text(CONFIG.replace("approved: true", "approved: false"), encoding="utf-8")

    assert scheduler.tick(NOON) == []
    assert store.entries == {}


def test_the_checkpoint_advances_only_after_a_run_returns(wired):
    # Covers: FR-REC-08
    container, store, scheduler, _ = wired
    container.source = FakeKnowledgeSource("confluence-eng", [document()], checkpoint="2026-09-24 12:00")

    scheduler.tick(NOON)

    assert store.checkpoints["confluence-eng"] == "2026-09-24 12:00"


def test_a_failed_run_leaves_the_checkpoint_where_it_was(wired):
    # Covers: FR-REC-08
    # Advancing past a failure would skip whatever that run never saw.
    container, store, scheduler, _ = wired
    store.set_checkpoint("confluence-eng", "2026-09-24 11:00")
    container.fail_with = RuntimeError("down")

    scheduler.tick(NOON)

    assert store.checkpoints["confluence-eng"] == "2026-09-24 11:00"


def test_recording_a_run_failing_does_not_take_down_the_scheduler(wired):
    # Losing a run's history is bad; losing the scheduler over it is worse.
    _, store, _, _ = wired

    def explode(*args, **kwargs):
        raise RuntimeError("history table is gone")

    container, _, scheduler, _ = wired
    container.runs.start_run = explode
    container.runs.finish_run = explode
    assert scheduler.tick(NOON) != []
    assert len(store.entries) == 1, "the run itself still happened"


class Gate:
    """A stand-in for the summarizer's check, counting how often it is asked."""

    def __init__(self, ok: bool = True) -> None:
        self.ok, self.calls = ok, 0

    def __call__(self) -> dict:
        self.calls += 1
        return {"ok": True} if self.ok else {"ok": False, "error": "403 Client Error: Forbidden"}


def gated(wired, gate):
    container, store, scheduler, path = wired
    return container, store, Scheduler(container, sources_file=path, check_summarizer=gate)


def test_an_unusable_summarizer_stops_a_run_before_it_catalogues_anything(wired):
    # Covers: FR-SCH-07
    gate = Gate(ok=False)
    _, store, scheduler = gated(wired, gate)

    scheduler.tick(NOON)

    assert store.entries == {}, "nothing was catalogued undescribed"
    assert len(store.runs) == 1
    assert "summarizer" in store.runs[0].error and "403" in store.runs[0].error


def test_a_working_summarizer_lets_the_run_through(wired):
    # Covers: FR-SCH-07
    _, store, scheduler = gated(wired, Gate(ok=True))
    scheduler.tick(NOON)
    assert len(store.entries) == 1 and store.runs[0].error is None


def test_the_next_cadence_tries_again_once_the_summarizer_is_back(wired):
    # Covers: FR-SCH-07
    gate = Gate(ok=False)
    container, store, scheduler = gated(wired, gate)
    scheduler.tick(NOON)

    gate.ok = True
    container.clock.advance(timedelta(minutes=15))  # the scheduler reads this clock
    scheduler.tick(NOON + timedelta(minutes=15))

    assert len(store.entries) == 1
    assert [run.error is None for run in store.runs] == [False, True]


def test_jobs_due_together_share_one_probe(wired):
    # Covers: FR-SCH-07
    container, store, scheduler, path = wired
    path.write_text(CONFIG + """  - id: confluence-ops
    kind: confluence
    enabled: true
    spaces: [OPS]
""", encoding="utf-8")
    gate = Gate()
    Scheduler(container, sources_file=path, check_summarizer=gate).tick(NOON)
    assert len(store.runs) == 2 and gate.calls == 1


def test_without_a_summarizer_configured_nothing_is_gated(wired):
    # The degraded mode (entries under their real titles) is a deliberate,
    # already-reported choice, not a defect to refuse over.
    _, store, scheduler, _ = wired
    scheduler.tick(NOON)
    assert len(store.entries) == 1


# -- run history, recovery and requests (spec §6.4a, §6.11) ---------------------


class Watching(FakeKnowledgeSource):
    """Records what the run history looked like while the source was being read."""

    def __init__(self, container, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen_by_history = None
        self._container = container

    def changed_since(self, checkpoint):
        self.seen_by_history = list(self._container.runs.runs)
        return super().changed_since(checkpoint)


def test_a_run_is_visible_while_it_is_still_running(wired):
    # Covers: FR-SCH-08
    container, _, scheduler, _ = wired
    watching = Watching(container, "confluence-eng", [document()])
    container.source = watching

    scheduler.tick(NOON)

    during = watching.seen_by_history
    assert [(run.status, run.finished_at) for run in during] == [(RunStatus.RUNNING, None)]
    assert container.runs.runs[0].status is RunStatus.SUCCESS


def test_a_finished_run_is_judged_success_warning_or_error(wired):
    # Covers: FR-SCH-08
    container, store, scheduler, _ = wired
    scheduler.tick(NOON)
    assert store.runs[-1].status is RunStatus.SUCCESS

    # A page that cannot become an entry is skipped and reported, not fatal.
    bad = SourceDocument(
        source_id="confluence-eng", external_id="9", title="No id", body="b",
        location=Location(kind="confluence", ref={}, url="https://wiki/9"), version="1",
    )
    container.source = FakeKnowledgeSource("confluence-eng", [document(), bad])
    scheduler.tick(NOON + timedelta(minutes=15))
    assert store.runs[-1].status is RunStatus.WARNING
    assert len(store.runs[-1].rejected) == 1 and "9" in store.runs[-1].rejected[0]

    container.fail_with = RuntimeError("down")
    scheduler.tick(NOON + timedelta(minutes=30))
    assert store.runs[-1].status is RunStatus.ERROR


def test_a_run_the_last_scheduler_never_finished_is_closed_when_this_one_starts(wired):
    # Covers: FR-SCH-08
    container, _, scheduler, _ = wired
    container.runs.start_run(source_id="confluence-eng", mechanism="incremental", started_at=NOON)
    container.queue.requests.append(
        SyncRequest(id=1, source_id="confluence-eng", status=RequestStatus.RUNNING)
    )

    scheduler.tick(NOON)

    stale = container.runs.runs[0]
    assert stale.status is RunStatus.INTERRUPTED and stale.error == INTERRUPTED
    assert container.queue.requests[0].status is RequestStatus.FAILED


def test_a_run_says_what_started_it_and_what_it_was(wired):
    # Covers: FR-SCH-09
    container, store, scheduler, _ = wired
    scheduler.tick(NOON)
    scheduled = store.runs[0]
    assert (scheduled.triggered_by, scheduled.dry_run, scheduled.forced) == (
        Trigger.SCHEDULED, False, False,
    )
    assert scheduled.seen == 1 and scheduled.checkpoint is None

    container.queue.enqueue(
        SyncRequest(source_id="confluence-eng", mode="full", dry_run=True, forced=True), at=NOON
    )
    scheduler.tick(NOON + timedelta(minutes=1))
    manual = store.runs[-1]
    assert (manual.triggered_by, manual.mode, manual.dry_run, manual.forced) == (
        Trigger.MANUAL, "full", True, True,
    )
    assert manual.mechanism == "full_scrape"


def test_a_run_records_the_total_its_source_stated(wired):
    # Covers: FR-SRC-09, FR-ADM-23
    container, store, scheduler, _ = wired
    container.source = FakeKnowledgeSource("confluence-eng", [document()], estimate=7)
    scheduler.tick(NOON)
    container.queue.enqueue(SyncRequest(source_id="confluence-eng", mode="full"), at=NOON)
    scheduler.tick(NOON + timedelta(minutes=1))
    assert store.runs[-1].docs_total == 7


def test_an_estimate_that_fails_leaves_the_run_without_a_total(wired):
    # Covers: FR-SRC-09
    container, store, scheduler, _ = wired

    def boom():
        raise RuntimeError("api down")

    container.source = FakeKnowledgeSource("confluence-eng", [document()])
    container.source.estimate_total = boom
    container.queue.enqueue(SyncRequest(source_id="confluence-eng", mode="full"), at=NOON)
    scheduler.tick(NOON)
    scheduler.tick(NOON + timedelta(minutes=1))
    assert store.runs[-1].docs_total is None
    assert store.runs[-1].status is not RunStatus.ERROR, "the bar is a convenience, not a dependency"


def test_content_counts_and_the_checkpoint_are_recorded(wired):
    # Covers: FR-SCH-09
    container, store, scheduler, _ = wired
    container.source = FakeKnowledgeSource("confluence-eng", [document()], checkpoint="cp-1")
    scheduler.tick(NOON)
    assert store.runs[0].checkpoint == "cp-1"
    assert (store.runs[0].content_stored, store.runs[0].content_purged) == (0, 0)


def test_a_restart_remembers_when_each_cadence_last_ran(wired):
    # Covers: FR-SCH-10
    container, store, _, path = wired
    ran = NOON - timedelta(minutes=5)
    container.runs.start_run(source_id="confluence-eng", mechanism="incremental", started_at=ran)
    container.runs.finish_run(1, finished_at=ran, counts={})
    # A fresh process: its own state, the same history.
    restarted = Scheduler(container, sources_file=path)

    assert restarted.tick(NOON) == [], "ran five minutes ago -- not due"
    assert [job.kind for job in restarted.tick(NOON + timedelta(minutes=10))] == [JobKind.INCREMENTAL]


def test_a_run_someone_asked_for_does_not_stand_in_for_the_cadence(wired):
    # Covers: FR-SCH-10
    container, _, scheduler, path = wired
    container.runs.start_run(
        source_id="confluence-eng", mechanism="incremental", started_at=NOON,
        triggered_by=Trigger.MANUAL,
    )
    container.runs.finish_run(1, finished_at=NOON, counts={})
    assert [job.kind for job in Scheduler(container, sources_file=path).tick(NOON)] == [JobKind.INCREMENTAL]


def test_a_source_another_process_is_syncing_is_left_alone(wired):
    # Covers: FR-SCH-05
    container, _, scheduler, _ = wired
    scheduler.tick(NOON)  # started; recovery has already happened
    container.runs.start_run(
        source_id="confluence-eng", mechanism="full_scrape", started_at=NOON,
        triggered_by=Trigger.CLI,
    )
    before = len(container.runs.runs)

    scheduler.tick(NOON + timedelta(minutes=15))

    assert len(container.runs.runs) == before, "no second run alongside the CLI's"
    # And the cadence was not consumed, so it goes as soon as the CLI is done.
    container.runs.finish_run(before, finished_at=NOON, counts={})
    assert scheduler.tick(NOON + timedelta(minutes=15, seconds=10)) != []


def serve(container, scheduler, **request):
    container.queue.enqueue(SyncRequest(**request), at=NOON)
    scheduler.tick(NOON)
    return container.queue.requests[-1]


def test_a_requested_sync_is_run_by_the_scheduler_and_answered(wired):
    # Covers: FR-SCH-11
    container, store, scheduler, _ = wired
    request = serve(container, scheduler, source_id="confluence-eng", mode="full")

    assert request.status is RequestStatus.DONE and request.error is None
    assert len(request.run_ids) == 1
    run = container.runs.get_run(request.run_ids[0])
    assert run.triggered_by is Trigger.MANUAL and run.mode == "full"
    assert len(store.entries) == 1


def test_a_requested_dry_run_changes_nothing(wired):
    # Covers: FR-SCH-11
    container, store, scheduler, _ = wired
    path_config = scheduler._sources_file
    path_config.write_text(CONFIG.replace("every: 15m", "every: 1d"), encoding="utf-8")
    # Make the scheduled job not due, so only the request runs.
    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:confluence-eng": NOON}, "since": NOON}
    )
    scheduler._started = True

    request = serve(container, scheduler, source_id="confluence-eng", mode="incremental", dry_run=True)

    assert request.status is RequestStatus.DONE
    assert store.entries == {}
    assert container.runs.get_run(request.run_ids[0]).dry_run is True


# -- the code layer's indexing pass rides a successful GitLab sync (plan P-3) --

GIT_CONFIG = """
approved: true
defaults:
  mechanisms:
    incremental:  { enabled: true, every: 15m }
    full_scrape:  { enabled: false }
    lazy_refresh: { enabled: false }
sources:
  - id: git-src
    kind: gitlab
    enabled: true
    base_url: https://git.example.com
    extract_code: true
    projects:
      - path: org/a
        ref: main
"""


def git_wired(tmp_path, monkeypatch, *, config: str = GIT_CONFIG, checkpoint: str | None = None):
    """A scheduler over one GitLab source, with the code layer's adapters
    swapped for the in-memory fakes."""
    store, clock = FakeEntryStore(), FakeClock(NOON)
    container = StubContainer(store, clock)
    container.code_graph = FakeCodeGraphStore(store)
    document = SourceDocument(
        source_id="git-src",
        external_id="org/a:docs/readme.md",
        title="Readme",
        body="# Readme",
        location=Location(
            kind="gitlab",
            ref={"project": "org/a", "path": "docs/readme.md"},
            url="https://git.example.com/org/a/-/blob/main/docs/readme.md",
        ),
        type=EntryType.DOC,
        version="1",
    )
    container.source = FakeKnowledgeSource(
        "git-src", [document], checkpoint=checkpoint,
        projects=(GitLabProject(path="org/a", ref="main"),),
    )
    path = tmp_path / "sources.yaml"
    path.write_text(config, encoding="utf-8")

    gateway = FakeCodeGateway()
    gateway.heads["org/a"] = "ca1"
    gateway.archives[("org/a", "ca1")] = b"tar"
    extractor = FakeCodeExtractor()
    extractor.drafts["org/a"] = CodeMapDraft(
        commit="ca1",
        nodes=(
            CodeNodeDraft(
                node_key="main", kind="function", label="main()",
                evidence=Evidence(file="srv.py", line=1, blob="b" * 40),
            ),
        ),
    )

    monkeypatch.setattr(
        "kb.adapters.outbound.source_factory.build_source",
        lambda config, env=None: container.source,
    )
    monkeypatch.setattr(
        "kb.adapters.outbound.source_factory.build_code_gateway",
        lambda source_config, env=None: gateway,
    )
    monkeypatch.setattr(
        "kb.adapters.outbound.source_factory.build_code_extractor",
        lambda: extractor,
    )
    store.runs = container.runs.runs
    return container, store, Scheduler(container, sources_file=path), gateway, extractor


def test_a_gitlab_sync_with_extraction_on_indexes_the_repositories(tmp_path, monkeypatch):
    # Covers: FR-CGR-01  (the hook's half: extraction rides the sync, keyed
    # by the checkpoint's commit) and FR-SYS-01 (the anchor comes out of the
    # same run).
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, checkpoint='{"org/a": "ca1"}'
    )

    scheduler.tick(NOON)

    # The sync itself ran, and the indexing pass followed it.
    assert len(store.entries) == 2  # the document, and the repository's anchor
    # The checkpoint named the head, so the only fetch is the archive it was
    # extracted from -- `head()` was never asked.
    assert gateway.fetches == [("org/a", "ca1")]
    assert extractor.calls == [("org/a", "ca1")]
    assert container.code_graph.get_map_commit("git-src", "org/a") == "ca1"
    assert container.code_graph.graph_writes == [("git-src", "org/a")]
    # The repository is anchored: one system entry, through the funnel.
    systems = [e for e in store.entries.values() if e.type is EntryType.SYSTEM]
    assert len(systems) == 1
    assert systems[0].external_id == "org/a"
    assert systems[0].location.url == "https://git.example.com/org/a"


def test_a_second_sync_at_an_unchanged_commit_does_no_code_work(tmp_path, monkeypatch):
    # Covers: FR-CGR-01  (SC-002: an unchanged sync costs nothing)
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, checkpoint='{"org/a": "ca1"}'
    )
    scheduler.tick(NOON)
    first_calls = list(extractor.calls)

    # The next cadence: same checkpoint, same commit.
    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:git-src": NOON}, "since": NOON}
    )
    scheduler._started = True
    scheduler.tick(NOON + timedelta(minutes=15))

    assert extractor.calls == first_calls  # no second extraction
    assert container.code_graph.graph_writes == [("git-src", "org/a")]  # one write ever


def test_a_dry_run_never_indexes(tmp_path, monkeypatch):
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, checkpoint='{"org/a": "ca1"}'
    )
    # Make the scheduled job not due, so only the dry-run request runs.
    path = scheduler._sources_file
    path.write_text(GIT_CONFIG.replace("every: 15m", "every: 1d"), encoding="utf-8")
    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:git-src": NOON}, "since": NOON}
    )
    scheduler._started = True

    request = serve(container, scheduler, source_id="git-src", mode="incremental", dry_run=True)

    assert request.status is RequestStatus.DONE
    assert store.entries == {}
    assert extractor.calls == []
    assert container.code_graph.replaced == []


def test_a_source_without_the_flag_never_indexes(tmp_path, monkeypatch):
    # Plan P-10: extraction is a per-source switch, off by default -- a GitLab
    # source that did not ask for it syncs documents and nothing more.
    config = GIT_CONFIG.replace("    extract_code: true\n", "")
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, config=config, checkpoint='{"org/a": "ca1"}'
    )

    scheduler.tick(NOON)

    assert len(store.entries) == 1  # the document synced
    assert extractor.calls == []
    assert container.code_graph.replaced == []


# -- the semantic pass rides the same sync (spec 010, US3, FR-FCT-01) -------------

FACT_CONFIG = GIT_CONFIG.replace(
    "    projects:",
    "    graph: {kinds: [consumes, serves], entity_types: [system]}\n    projects:",
)


def inferred_fact(subject: str = "main", object_: str = "/v1/things", repos=("git-src",)) -> FactDraft:
    return FactDraft(
        kind="consumes", subject=subject, object=object_,
        grade=ContractGrade.INFERRED, confidence=0.6, repos=repos,
        evidence=Evidence(file="srv.py", line=1, blob="b" * 40),
        evidence_at="b" * 40,
    )


def test_inference_rides_a_sync_that_indexed_code(tmp_path, monkeypatch):
    # Covers: FR-FCT-01
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, config=FACT_CONFIG, checkpoint='{"org/a": "ca1"}'
    )
    pipeline = FakeFactPipeline([inferred_fact()])
    container.fact_pipeline = pipeline

    scheduler.tick(NOON)

    assert len(pipeline.calls) == 1  # the model was asked once
    source_id, kinds, _ = pipeline.calls[0]
    assert source_id == "git-src"
    assert kinds == ("consumes", "serves")  # the closed vocabulary rides along
    assert container.code_graph.source_has_facts("git-src")
    # The run's own log says what the pass did (FR-ADM-23).
    lines = container.runs.run_lines(container.runs.runs[-1].id)
    assert any("fact inference: stored=1" in line for line in lines)


def test_a_steady_state_sync_asks_the_model_nothing(tmp_path, monkeypatch):
    # Covers: FR-FCT-01
    # Nothing moved and something is already stored: the semantic pass stays
    # out of the way -- the model costs nothing on an unchanged sync.
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, config=FACT_CONFIG, checkpoint='{"org/a": "ca1"}'
    )
    pipeline = FakeFactPipeline([inferred_fact()])
    container.fact_pipeline = pipeline
    scheduler.tick(NOON)
    after_first = len(pipeline.calls)

    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:git-src": NOON}, "since": NOON}
    )
    scheduler._started = True
    scheduler.tick(NOON + timedelta(minutes=15))

    assert len(pipeline.calls) == after_first  # no second round


def test_a_failed_inference_round_is_reported_and_retried(tmp_path, monkeypatch):
    # Covers: FR-FCT-01
    # SC-007's shape: the endpoint down degrades the semantic pass to a line
    # in the run's log; the sync is not failed, and the next sync retries
    # because nothing was stored.
    container, store, scheduler, gateway, extractor = git_wired(
        tmp_path, monkeypatch, config=FACT_CONFIG, checkpoint='{"org/a": "ca1"}'
    )
    pipeline = FakeFactPipeline(error=RuntimeError("endpoint down"))
    container.fact_pipeline = pipeline

    scheduler.tick(NOON)

    lines = container.runs.run_lines(container.runs.runs[-1].id)
    assert any("fact inference failed" in line for line in lines)
    # The sync itself completed: the failure is a line in the log, not a run.
    assert container.runs.get_run(container.runs.runs[-1].id).status is RunStatus.SUCCESS

    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:git-src": NOON}, "since": NOON}
    )
    scheduler._started = True
    scheduler.tick(NOON + timedelta(minutes=15))

    assert len(pipeline.calls) == 2  # the retry happened


# -- the review queue: the scheduler carries decisions out (FR-COR-02, FR-COR-03) --


def review_request(container, scheduler, fact_key: str, action: str, *, instructions=None):
    """One review request through the queue, served without a cadence run."""
    payload: dict = {"fact_key": fact_key, "action": action}
    if instructions is not None:
        payload["instructions"] = instructions
    container.queue.enqueue(
        SyncRequest(
            source_id="*", mode="incremental",
            kind=RequestKind.REVIEW_FACT, payload=payload,
        ),
        at=NOON,
    )
    scheduler._started = True  # this test is about the request, not the cadence
    scheduler._serve_requests(scheduler_config(scheduler._sources_file), None)
    return container.queue.requests[-1]


def seeded_review(wired, *, repos=("git-src",)):
    """A wired scheduler whose code graph holds one inferred fact, pending."""
    container, store, scheduler, _ = wired
    container.code_graph = FakeCodeGraphStore(store)
    fact = inferred_fact(repos=repos)
    container.code_graph.upsert_facts([fact])
    return container, store, scheduler, fact


def test_an_accept_request_stores_the_decision_and_completes(wired):
    # Covers: FR-COR-02
    container, store, scheduler, fact = seeded_review(wired)

    request = review_request(container, scheduler, fact.key, "accept")

    assert request.status is RequestStatus.DONE and request.error is None
    assert request.run_ids == ()  # a review decision writes no run
    decision = container.code_graph.decisions[("fact", fact.key)]
    assert decision.action is DecisionAction.ACCEPT
    assert decision.decided_by == "admin"


def test_a_reject_request_stores_the_decision_and_keeps_the_row(wired):
    # Covers: FR-COR-02, FR-COR-04
    # Nothing a reject stores is destroyed: the decision is recorded, the
    # generated row stays on disk.
    container, store, scheduler, fact = seeded_review(wired)

    request = review_request(container, scheduler, fact.key, "reject")

    assert request.status is RequestStatus.DONE
    assert container.code_graph.get_fact(fact.key) is not None
    assert container.code_graph.decisions[("fact", fact.key)].action is DecisionAction.REJECT


def test_a_correct_request_uses_the_instructions_once_then_blanks_them(wired):
    # Covers: FR-COR-03
    # One re-extraction round with the fresh instructions; the text is used
    # for that round and then blanked from the request row, so the history
    # keeps that a correction happened, never the words.
    container, store, scheduler, path = wired
    path.write_text(
        CONFIG.replace(
            "spaces: [ENG]",
            "spaces: [ENG]\n    graph: {kinds: [consumes], entity_types: [system]}",
        ),
        encoding="utf-8",
    )
    container.code_graph = FakeCodeGraphStore(store)
    container.code_graph.nodes.append(
        CodeNode(
            source_id="confluence-eng", project_path="eng", node_key="fn_x",
            kind="function", label="fn_x",
            evidence=Evidence(file="a.py", line=1, blob="b" * 40),
        )
    )
    fact = inferred_fact(subject="fn_x", repos=("confluence-eng",))
    container.code_graph.upsert_facts([fact])
    pipeline = FakeFactPipeline([])
    container.fact_pipeline = pipeline

    request = review_request(
        container, scheduler, fact.key, "correct",
        instructions="it redirects, not relays",
    )

    assert request.status is RequestStatus.DONE
    # The instructions were used for exactly one round ...
    assert len(pipeline.calls) == 1
    assert pipeline.calls[0][2] == "it redirects, not relays"
    # ... and blanked from the request row.
    assert request.payload.get("instructions") is None
    assert request.payload.get("fact_key") == fact.key  # the rest of the payload stays
    # The decision sits beside the fact, with the operator's words.
    decision = container.code_graph.decisions[("fact", fact.key)]
    assert decision.action is DecisionAction.CORRECT
    assert decision.correction == "it redirects, not relays"


def test_a_review_request_for_a_missing_fact_fails_with_a_reason(wired):
    # Covers: FR-COR-02
    container, store, scheduler, _ = wired
    container.code_graph = FakeCodeGraphStore(store)

    request = review_request(container, scheduler, "deadbeef", "accept")

    assert request.status is RequestStatus.FAILED
    assert "no fact deadbeef" in request.error


def test_a_review_request_with_a_bad_action_fails_with_a_reason(wired):
    # Covers: FR-COR-02
    container, store, scheduler, fact = seeded_review(wired)

    request = review_request(container, scheduler, fact.key, "telekinesis")

    assert request.status is RequestStatus.FAILED
    assert "telekinesis" in request.error


def test_every_enabled_source_can_be_requested_at_once(wired):
    # Covers: FR-SCH-11
    container, _, scheduler, path = wired
    path.write_text(CONFIG + """  - id: confluence-ops
    kind: confluence
    enabled: true
    spaces: [OPS]
  - id: confluence-off
    kind: confluence
    enabled: false
    spaces: [DORMANT]
""", encoding="utf-8")
    container.queue.enqueue(SyncRequest(source_id="*", mode="incremental"), at=NOON)
    scheduler._started = True  # skip the cadence run; this test is about the request

    scheduler._serve_requests(scheduler_config(path), None)

    request = container.queue.requests[0]
    assert request.status is RequestStatus.DONE
    assert sorted(container.runs.get_run(i).source_id for i in request.run_ids) == [
        "confluence-eng", "confluence-ops",
    ]


def scheduler_config(path):
    from kb.sources_config import load

    return load(path)


def test_a_requested_sync_that_fails_says_why(wired):
    # Covers: FR-SCH-11
    container, _, scheduler, _ = wired
    container.fail_with = RuntimeError("confluence is down")
    request = serve(container, scheduler, source_id="confluence-eng", mode="incremental")

    assert request.status is RequestStatus.FAILED
    assert "confluence-eng: confluence is down" in request.error
    assert container.runs.get_run(request.run_ids[0]).status is RunStatus.ERROR


def test_a_request_is_refused_while_syncing_is_switched_off(wired):
    # Covers: FR-SCH-11, FR-CFG-05
    container, store, scheduler, path = wired
    path.write_text(CONFIG.replace("approved: true", "approved: false"), encoding="utf-8")
    request = serve(container, scheduler, source_id="confluence-eng", mode="full")

    assert request.status is RequestStatus.FAILED and "switched off" in request.error
    assert store.entries == {}


def test_a_request_for_an_unknown_source_fails_naming_it(wired):
    # Covers: FR-SCH-11
    container, _, scheduler, _ = wired
    request = serve(container, scheduler, source_id="nope", mode="full")
    assert request.status is RequestStatus.FAILED and "nope" in request.error


def test_a_cancelled_request_is_never_served(wired):
    # Covers: FR-SCH-11
    container, store, scheduler, _ = wired
    request_id = container.queue.enqueue(SyncRequest(source_id="confluence-eng", mode="full"), at=NOON)
    assert container.queue.cancel(request_id, at=NOON) is True

    scheduler._started = True
    scheduler._serve_requests(scheduler_config(scheduler._sources_file), None)

    assert container.queue.requests[0].status is RequestStatus.CANCELLED
    assert all(run.triggered_by is not Trigger.MANUAL for run in container.runs.runs)


class CancelMidway(FakeSyncQueue):
    """A queue whose request reads as cancelled only after `before` polls:
    the first poll is the scheduler's check before the first target, so the
    request runs, then its cancellation takes hold partway through."""

    def __init__(self, before: int = 1) -> None:
        super().__init__()
        self.polls = 0
        self.before = before

    def is_cancelled(self, request_id: int) -> bool:
        self.polls += 1
        return self.polls > self.before


def test_cancelling_a_running_request_stops_its_run_and_is_not_a_failure(wired, monkeypatch):
    # Covers: FR-SCH-11
    # The poll throttle is for real runs (a query per document would be a
    # thousand round trips); set to zero here so ten fast documents still ask.
    monkeypatch.setattr("kb.adapters.inbound.scheduler.CANCEL_POLL_SECONDS", 0.0)
    container, store, scheduler, _ = wired
    container.source = FakeKnowledgeSource(
        "confluence-eng", [document(f"{i}") for i in range(10)]
    )
    queue = CancelMidway(before=2)
    scheduler._queue = queue
    scheduler._started = True  # only the request runs; the cadence is not due
    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:confluence-eng": NOON}, "since": NOON}
    )
    queue.enqueue(SyncRequest(source_id="confluence-eng", mode="incremental"), at=NOON)

    scheduler.tick(NOON)

    request = queue.requests[-1]
    assert request.status is RequestStatus.CANCELLED
    run = container.runs.get_run(request.run_ids[0])
    assert run.status is RunStatus.CANCELLED and run.error is None
    assert len(store.entries) == 1, "it stopped partway, not at the end"
    assert any(line.startswith("cancelled:") for line in container.runs.run_lines(run.id))


def test_a_cancelled_run_stores_no_checkpoint_and_the_next_run_finishes_the_work(wired, monkeypatch):
    # Covers: FR-SCH-14
    # A cancellation leaves the catalog partway and the cursor where it was:
    # the next scheduled run lists the same documents and finishes the job.
    monkeypatch.setattr("kb.adapters.inbound.scheduler.CANCEL_POLL_SECONDS", 0.0)
    container, store, scheduler, _ = wired
    container.source = FakeKnowledgeSource(
        "confluence-eng", [document(f"{i}") for i in range(10)], checkpoint="cp-1"
    )
    queue = CancelMidway(before=2)
    scheduler._queue = queue
    scheduler._started = True
    scheduler._state = scheduler._state.model_copy(
        update={"last_run": {"incremental:confluence-eng": NOON}, "since": NOON}
    )
    queue.enqueue(SyncRequest(source_id="confluence-eng", mode="incremental"), at=NOON)
    scheduler.tick(NOON)

    assert len(store.entries) == 1, "it stopped partway"
    assert store.get_checkpoint("confluence-eng") is None, "a cancelled run stores no checkpoint"

    # The cadence runs the source again, and the run picks the work up from
    # the beginning: nothing about the cancellation stopped it for good.
    scheduler.tick(NOON + timedelta(minutes=15))

    assert len(store.entries) == 10
    assert store.get_checkpoint("confluence-eng") == "cp-1"


def test_an_interrupted_run_does_not_stop_the_cadence(wired):
    # Covers: FR-SCH-14
    # A scheduled run the last process never finished is closed at startup and
    # counts as the attempt it was: the source runs again on its cadence.
    container, store, scheduler, _ = wired
    container.runs.start_run(source_id="confluence-eng", mechanism="incremental", started_at=NOON)

    scheduler.tick(NOON)
    assert container.runs.runs[0].status is RunStatus.INTERRUPTED
    assert len(store.runs) == 1, "the cadence is not due again within the interval"

    scheduler.tick(NOON + timedelta(minutes=15))

    assert len(store.runs) == 2 and store.runs[-1].status is RunStatus.SUCCESS


def test_cancelling_a_multi_target_request_skips_what_has_not_started(wired):
    # Covers: FR-SCH-11
    container, _, scheduler, path = wired
    path.write_text(CONFIG + """  - id: confluence-ops
    kind: confluence
    enabled: true
    spaces: [OPS]
""", encoding="utf-8")
    queue = CancelMidway(before=2)
    scheduler._queue = queue
    scheduler._started = True
    queue.enqueue(SyncRequest(source_id="*", mode="incremental"), at=NOON)

    scheduler._serve_requests(scheduler_config(path), None)

    request = queue.requests[0]
    assert request.status is RequestStatus.CANCELLED
    assert len(request.run_ids) == 1, "the first target ran; the second was skipped"
    assert container.runs.get_run(request.run_ids[0]).status is RunStatus.SUCCESS


def test_stored_text_can_be_purged_on_request(wired):
    # Covers: FR-SCH-11
    container, store, scheduler, _ = wired
    purged = []
    store.purge_content = lambda source_id: purged.append(source_id) or 3

    request = serve(container, scheduler, source_id="confluence-eng", kind=RequestKind.PURGE_CONTENT)

    assert "confluence-eng" in purged and request.status is RequestStatus.DONE
    run = container.runs.get_run(request.run_ids[0])
    assert (run.mechanism, run.content_purged) == ("purge", 3)


def test_the_heartbeat_reports_what_only_the_scheduler_can_see(wired):
    # Covers: FR-SCH-12
    container, _, _, path = wired
    scheduler = Scheduler(
        container, sources_file=path, environ={"CONFLUENCE_PAT": "s3cret-token-value"}
    )
    scheduler.tick(NOON)

    beat = container.heartbeats.last_beat()
    assert beat.beat_at == NOON and beat.approved is True and beat.config_error is None
    assert beat.credentials["confluence-eng"]["CONFLUENCE_PAT"] is True
    assert beat.credentials["confluence-eng"]["CONFLUENCE_PASSWORD"] is False
    # Names and yes/no -- a status page must not become a leak.
    assert "s3cret-token-value" not in beat.model_dump_json()


def test_the_heartbeat_says_where_the_approval_came_from_and_why_config_failed(wired):
    # Covers: FR-SCH-12
    container, _, scheduler, path = wired
    path.write_text(CONFIG.replace("approved: true", "approved: false"), encoding="utf-8")
    scheduler.tick(NOON)
    beat = container.heartbeats.last_beat()
    assert (beat.approved, beat.approved_from) == (False, "file")

    path.write_text("approved: true\nsources: [\n", encoding="utf-8")
    scheduler.tick(NOON + timedelta(seconds=10))
    assert container.heartbeats.last_beat().config_error


def test_the_heartbeat_reports_the_summarizers_last_verdict(wired):
    # Covers: FR-SCH-12
    gate = Gate(ok=False)
    container, _, scheduler = gated(wired, gate)
    scheduler.tick(NOON)
    scheduler.tick(NOON + timedelta(seconds=10))
    beat = container.heartbeats.last_beat()
    assert beat.summarizer == "failing" and "403" in beat.summarizer_error


def test_the_entries_of_a_source_that_is_gone_can_be_retired_on_request(wired):
    # Covers: FR-SCH-11, FR-ADM-16
    container, store, scheduler, path = wired
    scheduler.tick(NOON)  # catalogues one entry from confluence-eng
    assert len(store.entries) == 1
    # The source is deleted from the file; nothing will sync it again.
    path.write_text("approved: true\nsources: []\n", encoding="utf-8")
    container.queue.enqueue(SyncRequest(source_id="confluence-eng", kind=RequestKind.RETIRE_SOURCE), at=NOON)

    scheduler.tick(NOON + timedelta(minutes=1))

    request = container.queue.requests[-1]
    assert request.status is RequestStatus.DONE
    [entry] = store.entries.values()
    assert entry.deleted_at is not None, "soft-deleted, not erased (FR-REC-05)"
    run = container.runs.get_run(request.run_ids[0])
    assert (run.mechanism, run.missing, run.triggered_by) == ("retire", 1, Trigger.MANUAL)


def with_forms(container):
    from kb.application.ports.form_records import FormRecord
    from tests.application.fakes import FakeFormRecords

    container.forms = FakeFormRecords()
    container.forms.create(
        FormRecord(slug="glossary", title={"en": "Glossary"}, body="Terms we use.",
                   summary={"en": "Our terms."}),
        at=NOON,
    )
    return container.forms


def test_manual_records_are_published_on_request_even_when_the_source_file_is_broken(wired):
    # Covers: FR-SRC-07, FR-SCH-11
    container, store, scheduler, path = wired
    with_forms(container)
    path.write_text("sources: [this is not valid", encoding="utf-8")

    request = serve(container, scheduler, source_id="form", mode="full")

    assert request.status is RequestStatus.DONE, request.error
    [entry] = store.entries.values()
    assert (entry.source_id, entry.summary) == ("form", {"en": "Our terms."})
    run = container.runs.get_run(request.run_ids[0])
    assert (run.source_id, run.created, run.content_stored) == ("form", 1, 1)


def test_manual_records_are_published_while_syncing_is_switched_off(wired):
    # Covers: FR-SRC-07
    container, store, scheduler, path = wired
    with_forms(container)
    path.write_text(CONFIG.replace("approved: true", "approved: false"), encoding="utf-8")

    request = serve(container, scheduler, source_id="form", mode="full")

    assert request.status is RequestStatus.DONE, request.error
    assert len(store.entries) == 1


def test_syncing_everything_includes_the_manual_records(wired):
    # Covers: FR-SRC-07, FR-SCH-11
    container, store, scheduler, _ = wired
    with_forms(container)

    request = serve(container, scheduler, source_id="*", mode="full")

    assert request.status is RequestStatus.DONE, request.error
    assert sorted(container.runs.get_run(i).source_id for i in request.run_ids) == [
        "confluence-eng", "form",
    ]


def test_syncing_everything_skips_the_manual_records_when_there_are_none(wired):
    # Covers: FR-SRC-07
    container, _, scheduler, _ = wired
    container.forms = FakeFormRecords()

    request = serve(container, scheduler, source_id="*", mode="full")

    assert [container.runs.get_run(i).source_id for i in request.run_ids] == ["confluence-eng"]


def form_runs(container):
    return [r for r in container.runs.runs if r.source_id == "form"]


def test_a_saved_record_whose_request_was_lost_is_published_anyway(wired):
    # Covers: FR-SRC-07
    container, store, scheduler, _ = wired
    with_forms(container)  # saved, and nobody asked for it to be published

    scheduler.tick(NOON)

    assert [e.source_id for e in store.entries.values() if e.source_id == "form"] == ["form"]
    assert len(form_runs(container)) == 1


def test_a_deleted_record_whose_request_was_lost_is_retired_anyway(wired):
    # Covers: FR-SRC-07
    container, store, scheduler, _ = wired
    forms = with_forms(container)
    scheduler.tick(NOON)
    forms.delete("glossary")

    scheduler.tick(NOON + timedelta(seconds=90))

    [entry] = [e for e in store.entries.values() if e.source_id == "form"]
    assert entry.deleted_at is not None


def test_records_already_in_step_cost_nothing(wired):
    # Covers: FR-SRC-07
    container, _, scheduler, _ = wired
    with_forms(container)
    scheduler.tick(NOON)
    runs = len(form_runs(container))

    scheduler.tick(NOON + timedelta(seconds=90))
    scheduler.tick(NOON + timedelta(seconds=180))

    assert len(form_runs(container)) == runs


def test_records_that_keep_failing_are_retried_slowly_not_every_tick(wired):
    # Covers: FR-SRC-07
    container, store, scheduler, _ = wired
    with_forms(container)
    container.sync.execute = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database says no"))

    scheduler.tick(NOON)
    scheduler.tick(NOON + timedelta(seconds=10))
    scheduler.tick(NOON + timedelta(seconds=20))
    assert len(form_runs(container)) == 1, "one attempt, then it waits"
    scheduler.tick(NOON + timedelta(seconds=75))
    assert len(form_runs(container)) == 2


def test_an_unreadable_sources_file_still_lets_the_scheduler_beat_and_publish(wired):
    # Covers: FR-SCH-12
    container, store, scheduler, path = wired
    with_forms(container)
    path.write_bytes(b"sources: [\xff\xfe not utf-8")

    scheduler.tick(NOON)

    beat = container.heartbeats.last_beat()
    assert beat is not None and "UTF-8" in (beat.config_error or "")
    assert any(e.source_id == "form" for e in store.entries.values())
