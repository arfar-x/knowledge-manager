"""Run history, the request queue and the heartbeat against a real Postgres."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kb.application.ports.heartbeat import Heartbeat
from kb.application.ports.sync_queue import RequestKind, RequestStatus, SyncRequest
from kb.domain.runs import INTERRUPTED, RunStatus, Trigger

psycopg = pytest.importorskip("psycopg")

T0 = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def runs(store):
    from kb.adapters.outbound.postgres_runs import PostgresRunLog

    return PostgresRunLog(store.connection)


@pytest.fixture()
def queue(store):
    from kb.adapters.outbound.postgres_runs import PostgresSyncQueue

    return PostgresSyncQueue(store.connection)


@pytest.fixture()
def heartbeats(store):
    from kb.adapters.outbound.postgres_runs import PostgresHeartbeat

    return PostgresHeartbeat(store.connection)


def start(runs, source="jira", mechanism="incremental", at=T0, **kwargs):
    return runs.start_run(source_id=source, mechanism=mechanism, started_at=at, **kwargs)


# Covers: FR-SCH-08
def test_a_run_exists_from_its_start_and_is_judged_when_it_ends(runs):
    began = datetime.now(timezone.utc)  # "running" only counts while recent
    run_id = start(runs, at=began)
    assert runs.get_run(run_id).status is RunStatus.RUNNING
    assert runs.running_sources() == {"jira"}

    runs.finish_run(run_id, finished_at=began + timedelta(seconds=3), counts={"created": 2, "seen": 2})

    done = runs.get_run(run_id)
    assert done.status is RunStatus.SUCCESS and done.created == 2 and done.duration_ms == 3000
    assert runs.running_sources() == set()


# Covers: FR-SCH-08, FR-SCH-09
def test_rejected_documents_make_a_warning_and_an_error_beats_it(runs):
    warned = start(runs)
    runs.finish_run(warned, finished_at=T0, counts={}, rejected=["jira:A-1: no id"])
    assert runs.get_run(warned).status is RunStatus.WARNING
    assert runs.get_run(warned).rejected == ("jira:A-1: no id",)

    failed = start(runs, at=T0 + timedelta(minutes=1))
    runs.finish_run(failed, finished_at=T0, counts={}, rejected=["x"], error="down")
    assert runs.get_run(failed).status is RunStatus.ERROR


# Covers: FR-SCH-08
def test_runs_left_running_are_closed_as_interrupted(runs):
    run_id = start(runs)
    assert runs.close_interrupted(at=T0 + timedelta(minutes=5)) == 1
    closed = runs.get_run(run_id)
    assert (closed.status, closed.error) == (RunStatus.INTERRUPTED, INTERRUPTED)
    assert runs.close_interrupted(at=T0) == 0


# Covers: FR-SCH-08
def test_cancelled_and_interrupted_runs_are_not_counted_as_failed(runs):
    errored = start(runs, at=T0)
    runs.finish_run(errored, finished_at=T0, counts={}, error="x")
    cancelled = start(runs, at=T0 + timedelta(minutes=1))
    runs.finish_run(cancelled, finished_at=T0, counts={}, status=RunStatus.CANCELLED)
    start(runs, at=T0 + timedelta(minutes=2))
    runs.close_interrupted(at=T0 + timedelta(minutes=3))

    stats = runs.run_stats(since=T0 - timedelta(days=1))

    assert (stats.runs, stats.succeeded, stats.failed) == (3, 0, 1)


# Covers: FR-SCH-09
def test_a_run_records_what_started_it_and_what_it_was(runs):
    run_id = start(runs, triggered_by=Trigger.MANUAL, mode="full", dry_run=True, forced=True)
    runs.finish_run(
        run_id, finished_at=T0, counts={"content_stored": 4, "content_purged": 1}, checkpoint="abc"
    )
    got = runs.get_run(run_id)
    assert (got.triggered_by, got.mode, got.dry_run, got.forced) == (Trigger.MANUAL, "full", True, True)
    assert (got.content_stored, got.content_purged, got.checkpoint) == (4, 1, "abc")


# Covers: FR-SCH-10
def test_only_scheduled_finished_real_runs_set_the_cadence(runs):
    first = start(runs, at=T0)
    runs.finish_run(first, finished_at=T0, counts={})
    later = start(runs, at=T0 + timedelta(minutes=15))
    runs.finish_run(later, finished_at=T0, counts={})
    manual = start(runs, at=T0 + timedelta(hours=1), triggered_by=Trigger.MANUAL)
    runs.finish_run(manual, finished_at=T0, counts={})
    dry = start(runs, at=T0 + timedelta(hours=2), dry_run=True)
    runs.finish_run(dry, finished_at=T0, counts={})
    start(runs, at=T0 + timedelta(hours=3))  # still running

    assert runs.last_scheduled() == {"incremental:jira": T0 + timedelta(minutes=15)}


# Covers: FR-SCH-10, FR-SCH-14
def test_a_cancelled_or_interrupted_run_counts_as_the_attempt_and_blocks_nothing(runs):
    cancelled = start(runs, at=T0)
    runs.finish_run(cancelled, finished_at=T0, counts={}, status=RunStatus.CANCELLED)
    interrupted = start(runs, source="confluence", at=T0)
    runs.close_interrupted(at=T0 + timedelta(minutes=1))

    assert runs.running_sources() == set(), "neither holds its source's door"
    assert runs.last_scheduled() == {
        "incremental:jira": T0,
        "incremental:confluence": T0,
    }, "both count as the attempt, so the cadence runs again on schedule"


def test_runs_are_listed_newest_first_filtered_and_paged(runs):
    ids = []
    for index, source in enumerate(["a", "b", "a", "b", "a"]):
        run_id = start(runs, source=source, at=T0 + timedelta(minutes=index))
        runs.finish_run(
            run_id,
            finished_at=T0,
            counts={},
            error="boom" if index == 4 else None,
            rejected=("b:7: no page id",) if index == 1 else (),
        )
        ids.append(run_id)

    assert [r.id for r in runs.list_runs()] == ids[::-1]
    assert [r.id for r in runs.list_runs(source_id="a")] == [ids[4], ids[2], ids[0]]
    assert [r.id for r in runs.list_runs(statuses=[RunStatus.ERROR])] == [ids[4]]
    assert [r.id for r in runs.list_runs(statuses=[RunStatus.ERROR, RunStatus.WARNING])] == [ids[4], ids[1]]
    assert [r.id for r in runs.list_runs(before_id=ids[2], limit=2)] == [ids[1], ids[0]]
    assert runs.get_run(10_000) is None


def test_the_last_days_runs_are_counted_by_outcome(runs):
    for index, error in enumerate([None, None, "x"]):
        run_id = start(runs, at=T0 + timedelta(minutes=index))
        runs.finish_run(run_id, finished_at=T0, counts={}, error=error)
    start(runs, at=T0 + timedelta(minutes=9))
    old = start(runs, at=T0 - timedelta(days=3))
    runs.finish_run(old, finished_at=T0, counts={})

    stats = runs.run_stats(since=T0 - timedelta(days=1))

    assert (stats.runs, stats.succeeded, stats.failed, stats.running) == (4, 2, 1, 1)
    assert stats.success_rate == pytest.approx(2 / 3, abs=1e-3)
    assert runs.run_stats(since=T0 + timedelta(days=1)).success_rate is None


# Covers: FR-SCH-11
def test_requests_are_served_oldest_first_exactly_once(queue):
    first = queue.enqueue(SyncRequest(source_id="a", mode="full"), at=T0)
    second = queue.enqueue(SyncRequest(source_id="b", mode="incremental", dry_run=True), at=T0 + timedelta(seconds=1))

    claimed = queue.claim_next(at=T0 + timedelta(seconds=5))
    assert claimed.id == first and claimed.status is RequestStatus.RUNNING and claimed.mode == "full"
    assert queue.claim_next(at=T0).id == second
    assert queue.claim_next(at=T0) is None

    queue.finish_request(first, at=T0, status=RequestStatus.DONE, run_ids=[7, 8])
    done = next(r for r in queue.list_requests() if r.id == first)
    assert done.status is RequestStatus.DONE and done.run_ids == (7, 8)


# Covers: FR-SCH-11
def test_a_request_can_be_cancelled_until_it_finishes(queue):
    waiting = queue.enqueue(SyncRequest(source_id="a", mode="full"), at=T0)
    started = queue.enqueue(SyncRequest(source_id="b", mode="full"), at=T0 + timedelta(seconds=1))
    assert queue.cancel(waiting, at=T0) is True
    assert queue.is_cancelled(waiting) is True
    assert queue.claim_next(at=T0).id == started
    # A running request is cancellable too: the scheduler polls `is_cancelled`
    # while its run works and stops at the next document (FR-SCH-11).
    assert queue.cancel(started, at=T0) is True
    assert queue.is_cancelled(started) is True
    assert queue.cancel(started, at=T0) is False, "already cancelled; there is nothing to do"
    assert queue.claim_next(at=T0) is None


# Covers: FR-SCH-11
def test_requests_left_running_are_failed_at_startup(queue):
    queue.enqueue(SyncRequest(source_id="a", kind=RequestKind.PURGE_CONTENT), at=T0)
    queue.claim_next(at=T0)
    assert queue.fail_running(at=T0, error="gone") == 1
    [only] = queue.list_requests()
    assert (only.status, only.error, only.kind) == (RequestStatus.FAILED, "gone", RequestKind.PURGE_CONTENT)
    assert queue.list_requests(statuses=[RequestStatus.QUEUED]) == []


# Covers: FR-SCH-12
def test_the_heartbeat_is_one_row_that_is_rewritten(heartbeats, store):
    assert heartbeats.last_beat() is None
    heartbeats.beat(Heartbeat(beat_at=T0, credentials={"jira": {"JIRA_PAT": True}}))
    heartbeats.beat(
        Heartbeat(beat_at=T0 + timedelta(seconds=10), approved=False, approved_from="environment",
                  summarizer="failing", summarizer_error="403", working_on="full_scrape jira")
    )

    beat = heartbeats.last_beat()
    assert beat.beat_at == T0 + timedelta(seconds=10) and beat.approved is False
    assert (beat.approved_from, beat.summarizer, beat.working_on) == ("environment", "failing", "full_scrape jira")
    with store.connection.cursor() as cursor:
        cursor.execute("SELECT count(*) AS n FROM scheduler_heartbeat")
        assert cursor.fetchone()["n"] == 1


# -- the console's copy of the sources, and their history (FR-CFG-12) ---------------


@pytest.fixture()
def history(store):
    from kb.adapters.outbound.postgres_sources import PostgresSourceHistory

    return PostgresSourceHistory(store.connection)


def _config(*ids, enabled=True):
    from kb.sources_config import parse

    body = "".join(f"  - {{id: {i}, kind: jira, jql: x, enabled: {str(enabled).lower()}}}\n" for i in ids)
    return parse("sources:\n" + body, env={}, lenient=True)


# Covers: FR-CFG-12
def test_revisions_are_kept_newest_first_with_what_changed(history):
    first = history.record(action="file", source_id=None, actor="file", at=T0, before_text="", after_text="a",
                           diff="+a", after_hash="h1")
    second = history.record(action="update", source_id="jira", actor="admin (1.2.3.4)", at=T0 + timedelta(minutes=1),
                            before_text="a", after_text="b", diff="-a\n+b", after_hash="h2")
    assert history.last_hash() == "h2" and history.last_text() == "b"
    listed = history.revisions()
    assert [r.id for r in listed] == [second, first]
    assert (listed[0].action, listed[0].source_id, listed[0].actor, listed[0].diff) == ("update", "jira", "admin (1.2.3.4)", "-a\n+b")


# Covers: FR-CFG-12
def test_the_copy_follows_the_file_and_remembers_where_a_source_came_from(history):
    history.mirror(_config("a", "b"), created=["b"], at=T0)
    assert history.origins() == {"a": "yaml", "b": "ui"}

    history.mirror(_config("a", "b", "c"), created=[], at=T0)
    assert history.origins() == {"a": "yaml", "b": "ui", "c": "yaml"}, "a source keeps the origin it first had"

    history.mirror(_config("c"), created=[], at=T0)
    assert history.origins() == {"c": "yaml"}, "a source the file no longer has leaves the copy"


# Covers: FR-CFG-12
def test_the_copy_stores_each_sources_settings_as_data(history, store):
    history.mirror(_config("a", enabled=False), created=[], at=T0)
    with store.connection.cursor() as cursor:
        cursor.execute("SELECT kind, enabled, config FROM kb_source WHERE id = 'a'")
        row = cursor.fetchone()
    assert (row["kind"], row["enabled"], row["config"]["jql"]) == ("jira", False, "x")


def _kill_session(store, dsn) -> None:
    """What a database restart does to a connection: the server ends it."""
    with store.connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid() AS pid")
        pid = cursor.fetchone()["pid"]
    with psycopg.connect(dsn, autocommit=True) as other:
        other.execute("SELECT pg_terminate_backend(%s)", (pid,))


# Covers: NFR-DEP-09
def test_every_store_keeps_working_after_the_server_ends_its_connection(store, dsn, runs, queue, heartbeats):
    from kb.adapters.outbound.postgres_forms import PostgresFormRecords

    forms = PostgresFormRecords(store.connection)
    run_id = start(runs)

    _kill_session(store, dsn)
    store.connection._last_used -= 60  # idle long enough to have been dropped, as after a restart

    assert runs.get_run(run_id).source_id == "jira", "the run log reads again"
    assert queue.list_requests(limit=5) == [], "so does the queue"
    assert forms.list() == [], "and the manual records"
    store.ping()
    assert store.status()["entries"]["live"] == 0, "and the catalog"


# Covers: NFR-DEP-09
def test_a_call_cut_off_by_a_restart_fails_and_the_next_one_recovers(store, dsn, runs):
    store.connection._ping_after = 10**9  # nothing notices in advance this time
    _kill_session(store, dsn)
    with pytest.raises(psycopg.OperationalError):
        runs.list_runs(limit=1)
    assert runs.list_runs(limit=1) == []


# Covers: FR-SCH-08
def test_a_run_that_has_been_running_for_a_day_no_longer_blocks_its_source(runs):
    start(runs, source="wiki", at=datetime.now(timezone.utc) - timedelta(hours=30))
    start(runs, source="jira", at=datetime.now(timezone.utc) - timedelta(minutes=10))
    assert runs.running_sources() == {"jira"}


# Covers: FR-ADM-23
def test_run_lines_round_trip_and_the_progress_total(runs):
    finished = start(runs, source="wiki", mechanism="full_scrape")
    runs.append_lines(finished, ["start: full_scrape of wiki", "#1 -- a page"])
    runs.finish_run(
        finished,
        finished_at=T0 + timedelta(minutes=41),
        counts={"seen": 252, "created": 3},
    )

    running = start(runs, source="wiki", mechanism="full_scrape", at=T0 + timedelta(hours=1))
    runs.append_lines(running, ["start: full_scrape of wiki"])
    runs.append_lines(running, ["#1 -- a page", "#2 -- another page"])

    # Batches land in order, and the last completed full run gives the total
    # an in-progress run is measured against.
    assert runs.run_lines(running) == [
        "start: full_scrape of wiki",
        "#1 -- a page",
        "#2 -- another page",
    ]
    assert runs.last_full_seen("wiki", excluding_run=running) == 252
    assert runs.last_full_seen("somewhere-else", excluding_run=running) is None

    # A run whose source stated a total up front keeps it for the bar (FR-ADM-23).
    estimated = start(
        runs, source="wiki", mechanism="full_scrape", at=T0 + timedelta(hours=2), docs_total=42
    )
    assert runs.get_run(estimated).docs_total == 42
    assert runs.get_run(running).docs_total is None
