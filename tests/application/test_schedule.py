"""What the scheduler decides, without a scheduler.

Every rule here would otherwise be testable only by waiting, which is how
cadence bugs survive for weeks.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from kb.application.use_cases.schedule import Job, JobKind, ScheduleState, due
from kb.sources_config import SourcesConfig

NOON = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)


def config(**overrides) -> SourcesConfig:
    document = {
        "approved": True,
        "defaults": {
            "mechanisms": {
                "incremental": {"enabled": True, "every": "15m"},
                "full_scrape": {"enabled": True, "at": "03:00"},
                "webhook": {"enabled": False},
                "lazy_refresh": {"enabled": True, "stale_after": "24h"},
            }
        },
        "sources": [
            {"id": "confluence-eng", "kind": "confluence", "enabled": True, "spaces": ["ENG"]}
        ],
    }
    document.update(overrides)
    return SourcesConfig.model_validate(document)


def kinds(jobs: list[Job]) -> set[JobKind]:
    return {job.kind for job in jobs}


def test_deciding_what_is_due_is_pure():
    # Covers: FR-SCH-02
    # It takes a config, a state and a time, and returns jobs: no database, no
    # clock of its own, nothing to sleep through. That is what lets the
    # nightly-at-03:00 rule be tested in milliseconds.
    import inspect

    from kb.application.use_cases import schedule

    assert set(inspect.signature(schedule.due).parameters) == {
        "config", "state", "now", "refresh_drain_seconds",
    }
    # Same inputs, same answer, however many times it is asked.
    first = due(config(), ScheduleState(), NOON)
    assert all(due(config(), ScheduleState(), NOON) == first for _ in range(3))
    # And nothing it imports can touch the outside world.
    forbidden = {"psycopg", "requests", "httpx", "socket", "time"}
    assert not forbidden & set(vars(schedule))


def test_a_source_that_has_never_run_starts_immediately():
    # Covers: FR-SCH-01
    # Waiting a full interval would mean a source enabled at 09:00 is
    # catalogued at 09:15 at the earliest, and a nightly one tomorrow.
    jobs = due(config(), ScheduleState(), NOON)
    assert JobKind.INCREMENTAL in kinds(jobs)
    assert [job.source_id for job in jobs if job.kind is JobKind.INCREMENTAL] == ["confluence-eng"]


def test_the_incremental_cadence_is_what_the_config_says():
    # Covers: FR-SCH-01, FR-CFG-07
    state = ScheduleState(last_run={"incremental:confluence-eng": NOON})

    assert JobKind.INCREMENTAL not in kinds(due(config(), state, NOON + timedelta(minutes=14)))
    assert JobKind.INCREMENTAL in kinds(due(config(), state, NOON + timedelta(minutes=15)))


def test_a_source_can_override_the_default_cadence():
    # Covers: FR-CFG-07
    faster = config(sources=[{
        "id": "confluence-eng", "kind": "confluence", "enabled": True, "spaces": ["ENG"],
        "mechanisms": {"incremental": {"every": "5m"}},
    }])
    state = ScheduleState(last_run={"incremental:confluence-eng": NOON})
    assert JobKind.INCREMENTAL in kinds(due(faster, state, NOON + timedelta(minutes=5)))


def test_a_disabled_mechanism_produces_no_job_at_all():
    # Covers: FR-SCH-01, FR-CFG-07
    # This is the switch that keeps a nightly full scrape from running on the
    # 15-minute tick.
    off = config(defaults={"mechanisms": {
        "incremental": {"enabled": False},
        "full_scrape": {"enabled": False},
        "lazy_refresh": {"enabled": False},
    }})
    assert due(off, ScheduleState(), NOON) == []


def test_a_disabled_source_is_never_scheduled():
    # Covers: FR-SCH-01
    disabled = config(sources=[
        {"id": "confluence-eng", "kind": "confluence", "enabled": False, "spaces": ["ENG"]}
    ])
    assert due(disabled, ScheduleState(), NOON) == []


def test_nothing_is_scheduled_once_syncing_is_switched_off():
    # Covers: FR-CFG-05
    # Otherwise the review gate would only stop a human running sync by hand.
    assert due(config(approved=False), ScheduleState(), NOON) == []


def test_the_nightly_scrape_runs_after_its_hour_and_only_once_a_day():
    # Covers: FR-SCH-01
    yesterday_run = {"full_scrape:confluence-eng": NOON - timedelta(days=1)}
    state = ScheduleState(last_run=yesterday_run)
    three_am = NOON.replace(hour=3, minute=0)

    assert JobKind.FULL_SCRAPE not in kinds(due(config(), state, three_am - timedelta(minutes=1)))
    assert JobKind.FULL_SCRAPE in kinds(due(config(), state, three_am))

    after_running = ScheduleState(last_run={"full_scrape:confluence-eng": three_am})
    assert JobKind.FULL_SCRAPE not in kinds(due(config(), after_running, three_am + timedelta(hours=8)))


def test_starting_mid_afternoon_does_not_fire_a_missed_nightly_job():
    # A scheduler restarted at 15:00 must not immediately walk every source:
    # that is the one job expensive enough to be worth not running twice.
    assert JobKind.FULL_SCRAPE not in kinds(due(config(), ScheduleState(), NOON.replace(hour=15)))


def test_a_run_still_going_is_not_started_again():
    # Covers: FR-SCH-05
    # A full scrape of a 4,000-page space can outlast its own cadence.
    state = ScheduleState(running=frozenset({"incremental:confluence-eng"}))
    assert JobKind.INCREMENTAL not in kinds(due(config(), state, NOON))


def test_the_refresh_drain_is_scheduled_once_for_the_whole_catalog():
    # Covers: FR-REC-10
    # It works through what readers asked about, so it is not per source.
    jobs = [job for job in due(config(), ScheduleState(), NOON) if job.kind is JobKind.LAZY_REFRESH]
    assert len(jobs) == 1 and jobs[0].source_id is None


def test_the_refresh_drain_respects_its_switch_and_its_interval():
    # Covers: FR-CFG-07
    no_lazy = config(defaults={"mechanisms": {"lazy_refresh": {"enabled": False}}})
    assert JobKind.LAZY_REFRESH not in kinds(due(no_lazy, ScheduleState(), NOON))

    state = ScheduleState(last_run={"lazy_refresh:*": NOON})
    assert JobKind.LAZY_REFRESH not in kinds(due(config(), state, NOON + timedelta(seconds=30)))
    assert JobKind.LAZY_REFRESH in kinds(due(config(), state, NOON + timedelta(seconds=60)))


def test_every_source_is_scheduled_independently():
    # Covers: FR-SCH-03
    # One source falling behind, or failing, must not hold up the others.
    two = config(sources=[
        {"id": "confluence-eng", "kind": "confluence", "enabled": True, "spaces": ["ENG"]},
        {"id": "jira-pay", "kind": "jira", "enabled": True, "jql": "project = PAY"},
    ])
    state = ScheduleState(last_run={"incremental:confluence-eng": NOON})

    jobs = due(two, state, NOON + timedelta(minutes=1))

    assert [j.source_id for j in jobs if j.kind is JobKind.INCREMENTAL] == ["jira-pay"]


def test_a_job_says_why_it_is_due():
    # The log line that explains a run nobody asked for.
    jobs = due(config(), ScheduleState(), NOON)
    assert any("15m" in job.reason for job in jobs)


@pytest.mark.parametrize("bad", ["15mn", "soon", "0x10"])
def test_an_unparseable_cadence_is_an_error_not_silence(bad):
    # Treating "15mn" as "never" would be a scheduler that quietly does nothing.
    from kb.sources_config import ConfigError

    broken = config(defaults={"mechanisms": {"incremental": {"enabled": True, "every": bad}}})
    with pytest.raises(ConfigError):
        due(broken, ScheduleState(), NOON)


ZONES = ["UTC", "America/New_York", "Europe/Berlin", "Asia/Tokyo", "Australia/Lord_Howe", "Pacific/Auckland"]
# An ordinary day, then the days clocks change in the northern and southern hemispheres.
DAYS = [(2026, 9, 24), (2026, 3, 8), (2026, 3, 29), (2026, 10, 25), (2026, 11, 1), (2026, 4, 5), (2026, 10, 4)]


def _local(zone, year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=zone)


def _before(instant, minutes):
    """`minutes` earlier, by the instant rather than by the wall clock (a wall-clock
    subtraction lands on a time that does not exist on a spring-forward day)."""
    from datetime import timezone as _tz

    return (instant.astimezone(_tz.utc) - timedelta(minutes=minutes)).astimezone(instant.tzinfo)


@pytest.mark.parametrize("name", ZONES)
@pytest.mark.parametrize("day", DAYS)
def test_a_daily_time_means_that_hour_where_the_deployment_lives(name, day):
    # Covers: FR-SCH-06
    # `at: "03:00"` means 03:00 on the deployment's clock, in any zone and on days
    # when that clock changes: not at 03:00 UTC, and exactly once per day.
    from datetime import timezone as _tz
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(name)
    year, month, d = day
    three_am = _local(zone, year, month, d, 3)
    # The scheduler reads its last run back from the database as UTC.
    previous = (three_am - timedelta(days=1)).astimezone(_tz.utc)
    state = ScheduleState(last_run={"full_scrape:confluence-eng": previous})

    assert JobKind.FULL_SCRAPE not in kinds(due(config(), state, _before(three_am, 1)))
    assert JobKind.FULL_SCRAPE in kinds(due(config(), state, three_am))

    # Having run at 03:00, it does not run again later that day...
    ran = ScheduleState(last_run={"full_scrape:confluence-eng": three_am.astimezone(_tz.utc)})
    later = _local(zone, year, month, d, 15)
    assert JobKind.FULL_SCRAPE not in kinds(due(config(), ran, later))
    # ...and is due again the next day at 03:00.
    tomorrow = _local(zone, year, month, d, 3) + timedelta(days=1)
    assert JobKind.FULL_SCRAPE in kinds(due(config(), ran, tomorrow))


def test_a_daily_time_in_a_non_utc_zone_is_not_the_utc_hour():
    # Covers: FR-SCH-06
    # The reason TIMEZONE exists: a UTC clock would fire this at 03:00 UTC,
    # which is mid-morning somewhere else.
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("Asia/Tokyo")
    state = ScheduleState(last_run={"full_scrape:confluence-eng": _local(zone, 2026, 9, 23, 3)})
    three_am_utc_in_tokyo = datetime(2026, 9, 24, 3, 0, tzinfo=timezone.utc).astimezone(zone)  # 12:00 local
    assert three_am_utc_in_tokyo.hour == 12
    assert JobKind.FULL_SCRAPE in kinds(due(config(), state, three_am_utc_in_tokyo))  # already past 03:00 local
    assert JobKind.FULL_SCRAPE not in kinds(due(config(), ScheduleState(last_run={"full_scrape:confluence-eng": _local(zone, 2026, 9, 24, 3)}), three_am_utc_in_tokyo))


@pytest.mark.parametrize("name", ZONES)
def test_timestamps_from_different_zones_still_compare(name):
    # Covers: FR-SCH-06
    # Everything except a time of day compares instants, so a clock in one zone
    # and a stored timestamp in another must not produce a spurious "due".
    from zoneinfo import ZoneInfo

    last = NOON.astimezone(ZoneInfo(name))
    state = ScheduleState(last_run={"incremental:confluence-eng": last})
    assert JobKind.INCREMENTAL not in kinds(due(config(), state, NOON + timedelta(minutes=14)))
    assert JobKind.INCREMENTAL in kinds(due(config(), state, NOON + timedelta(minutes=16)))


# -- the schedule view (FR-SCH-13) -------------------------------------------


def rows(state: ScheduleState, now: datetime = NOON, **overrides):
    from kb.application.use_cases.schedule import next_due

    return next_due(config(**overrides), state, now)


def row(found, kind: JobKind, source_id: str | None = "confluence-eng"):
    return next(r for r in found if r.kind is kind and r.source_id == source_id)


def test_every_mechanism_of_every_source_is_listed_even_when_off():
    # Covers: FR-SCH-13
    found = rows(
        ScheduleState(),
        sources=[
            {"id": "a", "kind": "confluence", "enabled": True, "spaces": ["ENG"]},
            {"id": "b", "kind": "jira", "enabled": False, "jql": "project = X"},
        ],
    )
    assert {(r.source_id, r.kind) for r in found} >= {
        (sid, kind)
        for sid in ("a", "b")
        for kind in (JobKind.INCREMENTAL, JobKind.FULL_SCRAPE, JobKind.LAZY_REFRESH)
    }
    off = row(found, JobKind.INCREMENTAL, "b")
    assert off.enabled is False and off.reason == "source disabled" and off.due_at is None


def test_a_switched_off_mechanism_says_so_instead_of_vanishing():
    # Covers: FR-SCH-13
    found = rows(ScheduleState(), defaults={"mechanisms": {"full_scrape": {"enabled": False}}})
    nightly = row(found, JobKind.FULL_SCRAPE)
    assert nightly.enabled is False
    assert nightly.reason == "mechanism disabled"


def test_the_kill_switch_shows_on_every_row():
    # Covers: FR-SCH-13, FR-CFG-05
    found = rows(ScheduleState(), approved=False)
    assert all(not r.enabled and r.reason == "syncing is switched off" for r in found)


def test_the_next_incremental_run_is_one_interval_after_the_last():
    # Covers: FR-SCH-13
    state = ScheduleState(last_run={"incremental:confluence-eng": NOON - timedelta(minutes=5)})
    assert row(rows(state), JobKind.INCREMENTAL).due_at == NOON + timedelta(minutes=10)


def test_a_source_that_never_ran_is_due_now():
    # Covers: FR-SCH-13
    assert row(rows(ScheduleState()), JobKind.INCREMENTAL).due_at == NOON


@pytest.mark.parametrize(
    "now_offset_hours, last_run_offset_hours",
    [
        (0, None),      # noon, no history
        (0, -9),        # noon, ran at 03:00 today
        (0, -33),       # noon, last ran the day before yesterday: owed
        (-11, -24),     # 01:00, ran yesterday at noon: the hour has not come yet
        (-11, -33),     # 01:00, last ran the night before last
    ],
)
def test_next_due_agrees_with_due_at_every_instant_it_reports(now_offset_hours, last_run_offset_hours):
    # Covers: FR-SCH-13
    # The two are written separately, so this is what keeps them from drifting:
    # whatever `next_due` says is due now, `due` returns; whatever it says is
    # due later, `due` returns only at that later time.
    now = NOON + timedelta(hours=now_offset_hours)
    last = {} if last_run_offset_hours is None else {
        "full_scrape:confluence-eng": NOON + timedelta(hours=last_run_offset_hours),
        "incremental:confluence-eng": NOON + timedelta(hours=last_run_offset_hours),
    }
    # No history means "since the scheduler started", which is now.
    state = ScheduleState(last_run=last, since=now)
    for r in rows(state, now):
        if r.due_at is None or r.kind is JobKind.LAZY_REFRESH:
            continue
        job = (r.kind, r.source_id)
        due_now = {(j.kind, j.source_id) for j in due(config(), state, now)}
        assert (job in due_now) == (r.due_at <= now), (r.kind, r.due_at)
        at_due = {(j.kind, j.source_id) for j in due(config(), state, max(r.due_at, now))}
        assert job in at_due, (r.kind, r.due_at)


def test_a_running_job_is_reported_as_running():
    # Covers: FR-SCH-13
    state = ScheduleState(running=frozenset({"incremental:confluence-eng"}))
    assert row(rows(state), JobKind.INCREMENTAL).running is True


def test_a_nightly_job_with_no_history_first_runs_at_the_next_hour_not_never():
    # Covers: FR-SCH-10
    # Found while writing the schedule view: with nothing on record `due()`
    # never started a nightly job, and a freshly started scheduler has nothing
    # on record, so a deployment's nightly scrape would never have run.
    start = NOON
    state = ScheduleState(since=start)

    assert JobKind.FULL_SCRAPE not in kinds(due(config(), state, start)), "not a missed job"
    tomorrow_3am = datetime(2026, 9, 25, 3, 0, tzinfo=timezone.utc)
    assert JobKind.FULL_SCRAPE not in kinds(due(config(), state, tomorrow_3am - timedelta(minutes=1)))
    assert JobKind.FULL_SCRAPE in kinds(due(config(), state, tomorrow_3am))
    assert row(rows(state), JobKind.FULL_SCRAPE).due_at == tomorrow_3am


def test_without_a_start_time_or_history_a_nightly_job_has_no_time():
    # Covers: FR-SCH-13
    assert row(rows(ScheduleState()), JobKind.FULL_SCRAPE).due_at is None
