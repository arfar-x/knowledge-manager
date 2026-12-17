"""A run's log lines: batched so a long sync does not pay per line, ordered,
and never able to take the run down with them (FR-ADM-23)."""

# Covers: FR-ADM-23

from datetime import datetime, timezone

from kb.application.use_cases.run_recorder import LineCollector, RunRecorder
from kb.domain.runs import Trigger
from tests.application.fakes import FakeClock, FakeRunLog

NOON = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _recorder(runs):
    recorder = RunRecorder(runs, FakeClock(NOON))
    run_id = recorder.begin(
        source_id="src", mechanism="full_scrape", triggered_by=Trigger.SCHEDULED
    )
    return recorder, run_id


def test_the_collector_batches_until_flush():
    runs = FakeRunLog()
    _, run_id = _recorder(runs)
    collect = LineCollector(runs, run_id, flush_every=3)

    for index in range(5):
        collect(f"#{index}")

    # Three wrote themselves at the threshold; the last two are buffered.
    assert runs.lines[run_id] == ["#0", "#1", "#2"]
    collect.flush()
    assert runs.lines[run_id] == ["#0", "#1", "#2", "#3", "#4"]


def test_a_failure_to_write_lines_never_breaks_the_run():
    class Broken:
        def append_lines(self, run_id, lines):
            raise RuntimeError("the database went away")

    recorder, _ = _recorder(Broken())  # begin() swallows its own failure
    recorder.note(1, "start: full_scrape of src")  # must not raise
    collect = LineCollector(Broken(), 1, flush_every=1)
    collect("#1 -- a page")
    collect.flush()  # must not raise


def test_a_run_without_history_records_nothing_and_raises_nothing():
    recorder, run_id = _recorder(None)
    assert run_id is None
    recorder.note(run_id, "start: full_scrape of src")
    collect = LineCollector(None, run_id, flush_every=1)
    collect("#1 -- a page")
    collect.flush()
