"""The service that runs sync so nobody has to remember to.

Its own container, not a thread inside the MCP server: a full scrape of a large
space can run for minutes, and a search must never wait behind one (NFR-DEP-03).
It is also the only component holding both source credentials and a writable
database role.

The thinking is elsewhere. `use_cases/schedule.due()` decides what should run,
as a pure function of the config, the last run times and the clock; this module
sleeps, executes, records, and keeps going. That split is why a cadence rule can
be tested in milliseconds instead of by waiting a day for 03:00.

**A failure here is never fatal.** One source that is down must not stop the
others, and must not stop the scheduler: the error is recorded against the run
and the next cadence is attempted (FR-SCH-03).
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from kb.application.ports.heartbeat import Heartbeat
from kb.application.ports.sync_queue import (
    ALL_SOURCES,
    RequestKind,
    RequestStatus,
    SyncRequest,
)
from kb.application.use_cases.infer_facts import InferFacts
from kb.application.use_cases.refresh_entries import RefreshEntries
from kb.application.use_cases.run_recorder import LineCollector, RunRecorder
from kb.application.use_cases.schedule import Job, JobKind, ScheduleState, due
from kb.application.use_cases.sync_source import Mode
from kb.config import process_environment
from kb.domain.code_graph import Decision, DecisionAction, FactDraft
from kb.domain.content import ContentPolicy
from kb.domain.graph import Vocabulary
from kb.domain.runs import RunStatus, Trigger
from kb.domain.visibility import SourceAccess
from kb.sources_config import (
    FORM_SOURCE_ID,
    ConfigError,
    GitLabProject,
    GitLabSource,
    SourcesConfig,
    load,
)

logger = logging.getLogger("kb.scheduler")

#: How often to ask "what is due?". Well below the shortest real cadence, so a
#: 15-minute job starts within seconds of its time, and cheap enough that the
#: answer being "nothing" costs nothing.
TICK_SECONDS = 10.0

#: How long a summarizer verdict is reused. The check is a real completion, so
#: several sources falling due on the same tick should cost one, not one each --
#: but short enough that a recovered endpoint is noticed by the next cadence.
SUMMARIZER_VERDICT_TTL = timedelta(seconds=60)

#: How often a run in progress asks whether its request was cancelled. A query
#: per document would be a thousand round trips in the middle of a sync; five
#: seconds is the longest an operator waits for a cancellation to take hold.
CANCEL_POLL_SECONDS = 5.0


class RunCancelled(Exception):
    """Raised inside a run when the request that asked for it was cancelled:
    the run stops where it stands, recorded as cancelled (FR-SCH-11)."""


@dataclass
class _Result:
    """What one execution leaves behind, for the run's record."""

    counts: dict[str, int] = field(default_factory=dict)
    rejected: tuple[str, ...] = ()
    checkpoint: str | None = None


@dataclass
class _Outcome:
    run_id: int | None
    error: str | None
    cancelled: bool = False


#: Left on a request that was running when the scheduler died.
REQUEST_INTERRUPTED = "the scheduler stopped before this request finished"


class Scheduler:
    def __init__(
        self,
        container: Any,
        *,
        sources_file: Path,
        tick_seconds: float = TICK_SECONDS,
        check_summarizer: Callable[[], dict[str, Any]] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._container = container
        self._sources_file = sources_file
        self._tick = tick_seconds
        #: None when no summarizer is configured: entries are then catalogued
        #: under their real titles, a deliberate and already-reported mode.
        self._check_summarizer = check_summarizer
        self._environ = process_environment() if environ is None else environ
        self._verdict: tuple[datetime, str | None] | None = None
        self._state = ScheduleState()
        self._stop = threading.Event()
        self._started = False
        #: What the heartbeat says, refreshed by each tick and re-stamped by the
        #: thread that keeps beating while a long job holds the tick.
        self._pulse: Heartbeat | None = None
        self._working_on: str | None = None
        #: The tick thread and the heartbeat thread both write the pulse, over
        #: one connection; one at a time, so their statements cannot interleave.
        self._pulse_lock = threading.Lock()
        #: When the manual records were last found out of step with the catalog
        #: and published, so a persistent failure is retried, not hammered.
        self._forms_attempted: datetime | None = None
        #: The access last written to `source_visibility`, so an unchanged
        #: configuration costs no write per tick.
        self._applied_visibility: dict[str, SourceAccess] | None = None
        # Optional collaborators: a container without them (a unit test of one
        # concern) simply has no history, queue or heartbeat.
        self._runs = getattr(container, "runs", None)
        self._queue = getattr(container, "queue", None)
        self._heartbeats = getattr(container, "heartbeats", None)
        self._recorder = RunRecorder(self._runs, container.clock)

    # -- the loop ----------------------------------------------------------
    def run_forever(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.stop())
        logger.info("scheduler started; reading %s", self._sources_file)
        # A long sync holds the tick for minutes; the console must not read that
        # as a dead scheduler. Beating from its own thread, on its own database
        # connection, keeps the pulse honest in both directions: it stops when
        # the process does.
        threading.Thread(target=self._beat_forever, name="kb-heartbeat", daemon=True).start()
        while not self._stop.is_set():
            try:
                self.tick(self._now())
            except Exception:
                # Nothing in a tick is worth dying for: the config may be
                # half-edited, a source may be unreachable. Log it and take the
                # next tick.
                logger.exception("tick failed; continuing")
            self._stop.wait(self._tick)
        logger.info("scheduler stopped")

    def stop(self) -> None:
        self._stop.set()

    def _now(self) -> datetime:
        clock = getattr(self._container, "clock", None)
        return clock.now() if clock is not None else datetime.now(timezone.utc)

    # -- startup -----------------------------------------------------------
    def _start(self, now: datetime) -> None:
        """Once, before the first tick: recover from the last process's death
        and learn when each cadence last ran (FR-SCH-08, FR-SCH-10)."""
        if self._started:
            return
        self._started = True
        last_run: dict[str, datetime] = {}
        try:
            if self._runs is not None:
                closed = self._runs.close_interrupted(at=now)
                if closed:
                    logger.warning("closed %d run(s) the previous scheduler never finished", closed)
                last_run = dict(self._runs.last_scheduled())
            if self._queue is not None:
                self._queue.fail_running(at=now, error=REQUEST_INTERRUPTED)
        except Exception:
            logger.exception("could not recover state from the run history; starting fresh")
        self._state = ScheduleState(last_run=last_run, since=now)

    def tick(self, now: datetime) -> list[Job]:
        """Run whatever is due. Returns the jobs it ran, for tests and logs."""
        self._start(now)
        config: SourcesConfig | None
        try:
            config = load(self._sources_file)
            config_error = None
        except (ConfigError, OSError, UnicodeDecodeError) as exc:
            # A file being edited right now is the normal case for this, so it
            # is a warning and a skipped tick, not a crash loop. Whatever is
            # wrong with it, the heartbeat and the request queue still run.
            logger.warning("not scheduling: %s", exc)
            config, config_error = None, str(exc)

        self._beat(now, config, config_error)
        self._apply_visibility(config)
        # What a person asked for goes first: somebody is waiting on it.
        self._serve_requests(config, config_error)
        self._publish_pending_forms(now)
        if config is None:
            return []

        jobs = due(config, self._state, now)
        for job in jobs:
            self._run(job, config, now)
        return jobs

    # -- visibility (FR-VIS-03) ---------------------------------------------
    def _apply_visibility(self, config: SourcesConfig | None, *, force: bool = False) -> None:
        """Make `source_visibility` say what the configuration says.

        On every tick where it changed (so tightening a source's access takes
        effect within one tick, not at its next sync) and, via `force`, before
        any run writes a source's entries. The built-in `form` source is always
        unrestricted. An unreadable configuration leaves the table as it was:
        the rows already there keep protecting what they protect.
        """
        if config is None and not force:
            return
        wanted = {**(config.visibility() if config else {}), FORM_SOURCE_ID: SourceAccess()}
        if not force and wanted == self._applied_visibility:
            return
        try:
            self._container.store.apply_visibility(wanted, at=self._now())
            self._applied_visibility = wanted
        except Exception:
            logger.exception("could not record source visibility; will retry")
            self._applied_visibility = None
            if force:
                raise

    # -- the pulse ---------------------------------------------------------
    def _beat(self, now: datetime, config: SourcesConfig | None, config_error: str | None) -> None:
        if self._heartbeats is None:
            return
        from kb.adapters.outbound.source_factory import credential_presence

        summarizer, summarizer_error = "none", None
        if self._check_summarizer is not None:
            if self._verdict is None:
                summarizer = "unknown"
            elif self._verdict[1] is None:
                summarizer = "ok"
            else:
                summarizer, summarizer_error = "failing", self._verdict[1]

        self._pulse = Heartbeat(
            beat_at=now,
            approved=config.approved if config else True,
            approved_from=config.approved_from if config else "default",
            summarizer=summarizer,
            summarizer_error=summarizer_error,
            credentials=(
                {s.id: credential_presence(s, self._environ) for s in config.sources}
                if config
                else {}
            ),
            config_error=config_error,
            working_on=self._working_on,
        )
        self._write_pulse(self._pulse)

    def _write_pulse(self, pulse: Heartbeat) -> None:
        try:
            with self._pulse_lock:
                self._heartbeats.beat(pulse)
        except Exception:
            logger.exception("could not write the heartbeat")

    def _beat_forever(self) -> None:  # pragma: no cover -- a thread around _write_pulse
        while not self._stop.wait(self._tick):
            if self._pulse is not None:
                self._write_pulse(
                    self._pulse.model_copy(
                        update={"beat_at": self._now(), "working_on": self._working_on}
                    )
                )

    # -- running one scheduled job -----------------------------------------
    def _run(self, job: Job, config: SourcesConfig, now: datetime) -> None:
        key = ScheduleState.key(job.kind, job.source_id)
        if job.source_id and self._elsewhere_running(job.source_id):
            # The CLI (or another scheduler) is syncing this source right now:
            # FR-SCH-05. Not recorded as a run and `last_run` is untouched, so
            # the next tick tries again.
            logger.info("%s %s skipped: a run is already in progress", job.kind.value, job.source_id)
            return
        self._state = self._state.model_copy(
            update={"running": self._state.running | {key}}
        )
        try:
            logger.info("%s %s (%s)", job.kind.value, job.source_id or "", job.reason)
            self._perform(
                mechanism=job.kind.value,
                source_id=job.source_id,
                config=config,
                triggered_by=Trigger.SCHEDULED,
            )
        finally:
            # `last_run` moves whether the job succeeded or not: retrying a
            # broken source every ten seconds would hammer it and bury every
            # other job's log line.
            self._state = self._state.model_copy(
                update={
                    "running": self._state.running - {key},
                    "last_run": {**self._state.last_run, key: now},
                }
            )

    def _elsewhere_running(self, source_id: str) -> bool:
        if self._runs is None:
            return False
        try:
            return source_id in self._runs.running_sources()
        except Exception:
            logger.exception("could not ask which runs are in progress")
            return False

    def _perform(
        self,
        *,
        mechanism: str,
        source_id: str | None,
        config: SourcesConfig | None,
        triggered_by: Trigger,
        mode: str | None = None,
        dry_run: bool = False,
        forced: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> _Outcome:
        """One run, recorded at both ends. A failure becomes the run's error;
        a cancellation becomes the run's status, not its error."""
        label = source_id or "*"
        self._working_on = f"{mechanism} {label}"
        run_id = self._recorder.begin(
            source_id=label,
            mechanism=mechanism,
            triggered_by=triggered_by,
            mode=mode,
            dry_run=dry_run,
            forced=forced,
            docs_total=self._estimate_total(config, source_id, mechanism),
        )
        result, error, was_cancelled = _Result(), None, False
        try:
            result = self._execute(
                mechanism, source_id, config, mode=mode, dry_run=dry_run, forced=forced,
                manual=triggered_by is not Trigger.SCHEDULED, run_id=run_id,
                cancelled=cancelled,
            )
        except RunCancelled:
            was_cancelled = True
            logger.info("%s for %s was cancelled", mechanism, label)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            logger.exception("%s for %s failed", mechanism, label)
        finally:
            self._working_on = None
        self._recorder.end(
            run_id,
            counts=result.counts,
            rejected=result.rejected,
            checkpoint=result.checkpoint,
            error=error,
            status=RunStatus.CANCELLED if was_cancelled else None,
        )
        return _Outcome(run_id, error, cancelled=was_cancelled)

    def _require_usable_summarizer(self) -> None:
        """FR-SCH-07: the check `sync` applies (FR-CFG-09), before a run that
        would summarize. Without it, an endpoint that answers /models but
        refuses completions makes this loop catalogue every new document
        undescribed -- a warning per document, nothing refused -- and the only
        recovery is a forced re-sync."""
        if self._check_summarizer is None:
            return
        now = self._now()
        if self._verdict is None or now - self._verdict[0] >= SUMMARIZER_VERDICT_TTL:
            result = self._check_summarizer()
            problem = None if result.get("ok") else (
                result.get("error") or "it failed its structured-output check"
            )
            self._verdict = (now, problem)
        problem = self._verdict[1]
        if problem is not None:
            raise RuntimeError(
                f"summarizer is not usable, so nothing was synced rather than catalogued "
                f"undescribed (see `kb check`): {problem}"
            )

    def _estimate_total(
        self, config: SourcesConfig | None, source_id: str | None, mechanism: str
    ) -> int | None:
        """How many documents the run will present, when its source can say
        up front (FR-SRC-09, FR-ADM-23). Only a run that walks everything has
        a knowable total: an incremental run's is its changed count, which
        nothing can say before comparing. A source that cannot -- or fails
        while trying -- yields no total and the run proceeds; the bar is a
        convenience, never a dependency."""
        if mechanism not in (JobKind.FULL_SCRAPE.value, JobKind.INCREMENTAL.value):
            return None
        if config is None or source_id is None:
            return None
        try:
            if (
                mechanism == JobKind.INCREMENTAL.value
                and self._container.store.get_checkpoint(source_id)
            ):
                return None
            from kb.adapters.outbound.source_factory import build_source

            return build_source(config.source(source_id)).estimate_total()
        except Exception:
            logger.warning("could not estimate the document total of %s", source_id, exc_info=True)
            return None

    def _execute(
        self,
        mechanism: str,
        source_id: str | None,
        config: SourcesConfig | None,
        *,
        mode: str | None,
        dry_run: bool,
        forced: bool,
        manual: bool,
        run_id: int | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> _Result:
        if mechanism == "purge":
            purged = self._container.store.purge_content(source_id or "")
            return _Result(counts={"content_purged": purged})
        if mechanism == "retire":
            # The soft delete a full pass gives a vanished document (FR-REC-05),
            # for every entry of a source nothing will ever sync again. Kept
            # text goes with each entry (FR-CNT-06).
            store = self._container.store
            retired = store.mark_missing(
                store.ids_for_source(source_id or ""), at=self._container.clock.now()
            )
            # With its entries gone, a removed source's row can go too (FR-VIS-05).
            self._apply_visibility(config, force=True)
            return _Result(counts={"missing": retired})

        if not dry_run and mechanism != "retire":
            # Before any entry of the source is written (FR-VIS-03). A failure
            # fails the run: entries must not land without their row.
            self._apply_visibility(config, force=True)

        if source_id == FORM_SOURCE_ID and mechanism != JobKind.LAZY_REFRESH.value:
            return self._publish_forms(dry_run=dry_run, forced=forced)
        if config is None:
            raise RuntimeError("the source configuration cannot be read (see the heartbeat)")
        if manual:
            # A scheduled run never gets here with syncing off (`due` returns
            # nothing); a requested one must be refused the same way.
            config.require_approved()
        if not dry_run:
            self._require_usable_summarizer()

        if mechanism == JobKind.LAZY_REFRESH.value:
            report = self._refresher(config).execute()
            if report.failed:
                logger.warning("refresh failures: %s", "; ".join(report.failed))
            return _Result(counts={"updated": report.refreshed, "unchanged": report.unchanged})

        from kb.adapters.outbound.source_factory import build_source

        source_config = config.source(source_id or "")
        source = build_source(source_config)
        sync_mode = Mode.FULL if mechanism == JobKind.FULL_SCRAPE.value else Mode.INCREMENTAL
        checkpoint = self._container.store.get_checkpoint(source.source_id)

        # The run's own log (FR-ADM-23): start, one line per document, the
        # rejections and the totals -- what the console shows instead of
        # anybody opening the scheduler's stdout.
        collect = LineCollector(self._runs, run_id)
        flags = " ".join(flag for flag, on in (("dry run", dry_run), ("forced", forced)) if on)
        self._recorder.note(
            run_id,
            f"start: {mechanism} of {source.source_id}" + (f" ({flags})" if flags else ""),
        )

        last_checked = [-float("inf")]  # the first document always asks

        def progress(index: int, document) -> None:
            collect(f"#{index} -- {document.title or document.external_id}")
            # The cancellation checkpoint: the only moment a running sync can
            # be interrupted, throttled so a fast source does not turn into a
            # thousand queries (FR-SCH-11).
            if cancelled is None:
                return
            now = time.monotonic()
            if now - last_checked[0] < CANCEL_POLL_SECONDS:
                return
            last_checked[0] = now
            if cancelled():
                collect(f"cancelled: the request was cancelled after #{index}")
                collect.flush()
                raise RunCancelled(index)

        try:
            report = self._container.sync.execute(
                source,
                mode=sync_mode,
                dry_run=dry_run,
                force=forced,
                checkpoint=checkpoint,
                on_progress=progress,
                content=config.content_policy_for(source_config),
                vocabulary=config.vocabulary_for(source_config),
            )
        except RunCancelled:
            raise  # the run's own log already says why it stopped
        except Exception as exc:
            collect(f"failed: {str(exc).strip() or type(exc).__name__}")
            collect.flush()
            raise
        for item in report.rejected:
            collect(f"rejected {item}")
        collect(
            f"done: seen={report.seen} created={report.created} updated={report.updated} "
            f"unchanged={report.unchanged} revived={report.revived} missing={report.missing}"
        )
        collect.flush()
        if report.checkpoint and not dry_run:
            # Only after the run returned: a checkpoint advanced past a failure
            # would skip whatever that run never saw.
            self._container.store.set_checkpoint(source.source_id, report.checkpoint)
        code_counts: dict[str, int] = {}
        if not dry_run and isinstance(source_config, GitLabSource) and source_config.extract_code:
            # The code layer's indexing pass rides a successful sync (plan
            # P-3): the checkpoint is the heads, and only the projects whose
            # commit moved are extracted. It never fails the sync -- a
            # failure is recorded in the run's log and retried next cadence.
            try:
                code_counts = self._index_code(
                    source_config, report.checkpoint, collect, source.effective_projects()
                )
            except Exception as exc:
                collect(f"code indexing failed: {exc}")
                logger.exception("code indexing after %s failed", source.source_id)
            collect.flush()
        fact_counts: dict[str, int] = {}
        if not dry_run and isinstance(source_config, GitLabSource) and source_config.extract_code:
            # The semantic pass rides the same successful sync (plan P-3's
            # reasoning, FR-FCT-01): when the code layer moved, or when
            # nothing was stored yet -- a first inference, or one retried
            # after a failed round. It never fails the sync either (SC-007).
            try:
                fact_counts = self._infer_facts(
                    source.source_id, source_config, config, code_counts, collect
                )
            except Exception as exc:
                collect(f"fact inference failed: {exc}")
                logger.exception("fact inference after %s failed", source.source_id)
            collect.flush()
        if report.rejected:
            logger.warning("%s rejected %d documents: %s", source.source_id,
                           len(report.rejected), "; ".join(report.rejected[:5]))
        return _Result(
            counts={
                **report.model_dump(
                    include={
                        "seen", "created", "updated", "unchanged", "revived", "missing",
                        "summarized", "content_stored", "content_purged",
                    }
                ),
                **code_counts,
                **fact_counts,
            },
            rejected=report.rejected,
            checkpoint=report.checkpoint,
        )

    def _index_code(
        self,
        config: GitLabSource,
        checkpoint: str | None,
        collect: LineCollector,
        projects: Sequence[GitLabProject],
    ) -> dict[str, int]:
        """One indexing run over the source's repositories: fetch what moved,
        extract it, store the map and the project's rows, and anchor each
        repository with its `system` entry through the same funnel (FR-SYS-01).

        The project list is the source's own expanded one -- a group-named
        source arrives here with every discovered project (FR-SRC-08).
        """
        from kb.adapters.outbound.gitlab_source import checkpoint_heads
        from kb.adapters.outbound.source_factory import (
            build_code_extractor,
            build_code_gateway,
        )
        from kb.application.use_cases.index_repositories import (
            IndexedProject,
            IndexRepositories,
        )

        projects_indexed = tuple(
            IndexedProject(
                source_id=config.id,
                project_path=project.path,
                ref=project.ref,
                url=f"{config.base_url.rstrip('/')}/{project.path}",
                location_kind=config.kind,
            )
            for project in projects
        )
        if not projects_indexed:
            return {}
        report = IndexRepositories(
            build_code_gateway(config),
            build_code_extractor(),
            self._container.code_graph,
            self._container.reconcile,
            self._container.clock,
        ).execute(projects_indexed, heads=checkpoint_heads(checkpoint))
        for failure in report.failed:
            collect(f"code indexing failed: {failure}")
            logger.warning("code indexing: %s", failure)
        collect(
            f"code indexing: indexed={report.indexed} skipped={report.skipped} "
            f"systems={report.systems} failed={len(report.failed)}"
        )
        return {
            "code_indexed": report.indexed,
            "code_skipped": report.skipped,
            "code_systems": report.systems,
            "code_failed": len(report.failed),
        }

    def _infer_facts(
        self,
        source_id: str,
        source_config: GitLabSource,
        config: SourcesConfig,
        code_counts: Mapping[str, int],
        collect: LineCollector,
    ) -> dict[str, int]:
        """One inference round over a source's stored graph (FR-FCT-01).

        Runs when the code layer just moved, or when the source has no
        stored facts yet -- the retry guard for a round that failed or never
        ran, which stored nothing and must not wait forever. A steady-state
        sync with nothing moved and something stored asks the model nothing.
        """
        pipeline = getattr(self._container, "fact_pipeline", None)
        store = getattr(self._container, "code_graph", None)
        if pipeline is None or store is None:
            return {}
        if not (code_counts.get("code_indexed", 0) or not store.source_has_facts(source_id)):
            return {}
        report = InferFacts(store, pipeline).execute(
            source_id, vocabulary=config.vocabulary_for(source_config)
        )
        if report.failed:
            collect("fact inference failed; the next sync retries it")
            return {"facts_failed": 1}
        if report.skipped:
            return {}
        collect(
            f"fact inference: stored={report.stored} rejected={report.rejected} "
            f"decisions_cleared={report.decisions_cleared}"
        )
        return {
            "facts_stored": report.stored,
            "facts_rejected": report.rejected,
            "facts_decisions_cleared": report.decisions_cleared,
        }

    #: How often an out-of-step set of manual records is retried.
    FORMS_RETRY = timedelta(seconds=60)

    def _publish_pending_forms(self, now: datetime) -> None:
        """Bring the manual records in step with the catalog when a request to do
        so was lost (a scheduler restarted mid-request, a failed enqueue): the
        records are the source of truth, and nothing else would ever notice that
        a save or a delete had not arrived (FR-SRC-07). Checked every tick, cheap
        when nothing is wrong, and retried at most once a minute when it is."""
        forms = getattr(self._container, "forms", None)
        if forms is None or self._elsewhere_running(FORM_SOURCE_ID):
            return
        if self._forms_attempted and now - self._forms_attempted < self.FORMS_RETRY:
            return
        try:
            records = {r.slug: r for r in forms.list()}
            store = self._container.store
            live = store.ids_for_source(FORM_SOURCE_ID)
            from kb.domain.identity import entry_id_for

            stale = bool(live - {entry_id_for(FORM_SOURCE_ID, slug) for slug in records})
            if not stale:
                for slug, record in records.items():
                    entry = store.get(entry_id_for(FORM_SOURCE_ID, slug))
                    if entry is None or entry.deleted_at is not None or entry.source_version != str(record.revision):
                        stale = True
                        break
        except Exception:
            logger.exception("could not compare the manual records with the catalog")
            return
        if not stale:
            return
        self._forms_attempted = now
        logger.info("the manual records are out of step with the catalog; publishing them")
        self._perform(
            mechanism=JobKind.FULL_SCRAPE.value,
            source_id=FORM_SOURCE_ID,
            config=None,
            triggered_by=Trigger.SCHEDULED,
            mode=Mode.FULL.value,
        )

    def _publish_forms(self, *, dry_run: bool, forced: bool) -> _Result:
        """The manual records, through the same funnel as any source.

        Neither the `approved` switch nor the summarizer gate applies: nothing
        here touches an outside system, and an operator-approved summary is
        used as written -- the model is not asked (FR-SRC-07, FR-ADM-13). A
        full pass always, so a deleted record is noticed. Works with an
        unreadable source file too: it does not depend on one.
        """
        from kb.adapters.outbound.form_source import FormKnowledgeSource

        source = FormKnowledgeSource(self._container.forms)
        report = self._container.sync.execute(
            source,
            mode=Mode.FULL,
            dry_run=dry_run,
            force=forced,
            content=ContentPolicy(store=True),  # always: this is how agents read them
        )
        return _Result(
            counts=report.model_dump(
                include={
                    "seen", "created", "updated", "unchanged", "revived", "missing",
                    "summarized", "content_stored", "content_purged",
                }
            ),
            rejected=report.rejected,
        )

    def _refresher(self, config: SourcesConfig) -> RefreshEntries:
        from kb.adapters.outbound.form_source import FormKnowledgeSource
        from kb.adapters.outbound.source_factory import build_source

        def resolve(source_id: str):
            if source_id == FORM_SOURCE_ID:
                return FormKnowledgeSource(self._container.forms)
            for source in config.enabled_sources():
                if source.id == source_id:
                    return build_source(source)
            return None

        def resolve_content(source_id: str) -> ContentPolicy:
            if source_id == FORM_SOURCE_ID:
                return ContentPolicy(store=True)
            for source in config.sources:
                if source.id == source_id:
                    return config.content_policy_for(source)
            return ContentPolicy.off()

        def resolve_vocabulary(source_id: str) -> Vocabulary | None:
            # The form source carries no vocabulary: manual records hold
            # their author's approved summary, not model claims (FR-REL-02).
            for source in config.sources:
                if source.id == source_id:
                    return config.vocabulary_for(source)
            return None

        return RefreshEntries(
            self._container.store,
            self._container.reconcile,  # the same funnel every mechanism uses
            resolve,
            self._container.clock,
            resolve_content=resolve_content,
            resolve_vocabulary=resolve_vocabulary,
        )

    # -- requests from the console (FR-SCH-11) ------------------------------
    def _serve_requests(self, config: SourcesConfig | None, config_error: str | None) -> None:
        if self._queue is None:
            return
        while not self._stop.is_set():
            try:
                request = self._queue.claim_next(at=self._now())
            except Exception:
                logger.exception("could not read the request queue")
                return
            if request is None:
                return
            self._serve(request, config, config_error)

    def _serve(self, request: SyncRequest, config: SourcesConfig | None, config_error: str | None) -> None:
        if request.kind is RequestKind.REVIEW_FACT:
            # A review decision is not a sync: it names one fact, carries out
            # accept/reject/correct, and blanks a correction's instructions
            # once they have run (FR-COR-02, FR-COR-03). It writes no run.
            self._serve_review(request, config)
            return
        run_ids: list[int] = []
        errors: list[str] = []
        cancelled = False
        is_cancelled = lambda: self._queue.is_cancelled(request.id)
        try:
            for target in self._targets(request, config):
                if is_cancelled():
                    cancelled = True
                    break
                if self._elsewhere_running(target):
                    errors.append(f"{target}: a run is already in progress")
                    continue
                if request.kind in (RequestKind.PURGE_CONTENT, RequestKind.RETIRE_SOURCE):
                    outcome = self._perform(
                        mechanism="purge" if request.kind is RequestKind.PURGE_CONTENT else "retire",
                        source_id=target,
                        config=config,
                        triggered_by=Trigger.MANUAL,
                    )
                else:
                    full = request.mode == Mode.FULL.value
                    outcome = self._perform(
                        mechanism=JobKind.FULL_SCRAPE.value if full else JobKind.INCREMENTAL.value,
                        source_id=target,
                        config=config,
                        triggered_by=Trigger.MANUAL,
                        mode=Mode.FULL.value if full else Mode.INCREMENTAL.value,
                        dry_run=request.dry_run,
                        forced=request.forced,
                        cancelled=is_cancelled,
                    )
                if outcome.run_id is not None:
                    run_ids.append(outcome.run_id)
                if outcome.cancelled:
                    cancelled = True
                    break
                if outcome.error:
                    errors.append(f"{target}: {outcome.error}")
        except Exception as exc:
            errors.append(str(exc) or type(exc).__name__)
            logger.exception("request %s failed", request.id)
        if not cancelled and config is None and not run_ids and not errors:
            errors.append(f"the source configuration cannot be read: {config_error}")
        if not cancelled:
            # A cancellation that landed while the last run was ending still
            # counts: the request must not be answered done after the operator
            # asked for it to stop (FR-SCH-11).
            cancelled = is_cancelled()
        try:
            self._queue.finish_request(
                request.id,
                at=self._now(),
                status=(
                    RequestStatus.CANCELLED if cancelled
                    else RequestStatus.FAILED if errors
                    else RequestStatus.DONE
                ),
                run_ids=run_ids,
                error="; ".join(errors) or None,
            )
        except Exception:
            logger.exception("could not record the outcome of request %s", request.id)

    def _serve_review(self, request: SyncRequest, config: SourcesConfig | None) -> None:
        """Carry one review decision out (FR-COR-02). The console only queued
        it; this is the one place a decision is written, and the one place a
        correction's instructions are used -- then blanked, so the text never
        persists into later re-extractions (FR-COR-03)."""
        payload = request.payload or {}
        fact_key = payload.get("fact_key")
        action = payload.get("action")
        instructions = payload.get("instructions")
        errors: list[str] = []
        try:
            self._carry_out_review(request, fact_key, action, instructions, config)
        except Exception as exc:  # noqa: BLE001 - one bad decision, one report
            errors.append(str(exc).strip() or type(exc).__name__)
            logger.exception("review request %s failed", request.id)
        if instructions is not None:
            # Used one round: blank them from the row so they never persist.
            try:
                self._queue.blank_payload(request.id, "instructions")
            except Exception:  # noqa: BLE001
                logger.exception("could not blank request %s's instructions", request.id)
        try:
            self._queue.finish_request(
                request.id,
                at=self._now(),
                status=RequestStatus.FAILED if errors else RequestStatus.DONE,
                error="; ".join(errors) or None,
            )
        except Exception:  # noqa: BLE001
            logger.exception("could not record the outcome of request %s", request.id)

    def _carry_out_review(
        self,
        request: SyncRequest,
        fact_key: str | None,
        action: str | None,
        instructions: str | None,
        config: SourcesConfig | None,
    ) -> None:
        if not fact_key or not action:
            raise ValueError("a review request must name a fact and an action")
        decision_action = DecisionAction(action)  # a bad value raises here
        store = self._container.code_graph
        fact = store.get_fact(fact_key)
        if fact is None:
            raise ValueError(f"no fact {fact_key}")
        if decision_action is DecisionAction.CORRECT:
            # One re-extraction round with the fresh instructions; the fact it
            # judges is the version that comes back (FR-COR-03).
            self._rerun_inference(fact, instructions, config)
            fact = store.get_fact(fact_key) or fact
        store.store_decision(
            Decision(
                item_kind="fact",
                item_key=fact.key,
                action=decision_action,
                correction=instructions if decision_action is DecisionAction.CORRECT else None,
                evidence_at=fact.evidence_at,
                decided_by=request.requested_by,
            )
        )

    def _rerun_inference(
        self, fact: FactDraft, instructions: str | None, config: SourcesConfig | None
    ) -> None:
        """One inference round over the sources a fact names, with the
        correction's instructions (FR-COR-03). The model is consulted here, at
        sync, never on a question path."""
        pipeline = getattr(self._container, "fact_pipeline", None)
        if pipeline is None:
            raise ValueError("no fact pipeline configured; cannot run a correction round")
        for source_id in fact.repos:
            vocabulary = self._vocabulary_for_source(source_id, config)
            InferFacts(self._container.code_graph, pipeline).execute(
                source_id, vocabulary=vocabulary, instructions=instructions
            )

    def _vocabulary_for_source(
        self, source_id: str, config: SourcesConfig | None
    ) -> Vocabulary | None:
        if config is None:
            return None
        for source in config.sources:
            if source.id == source_id:
                return config.vocabulary_for(source)
        return None

    def _targets(self, request: SyncRequest, config: SourcesConfig | None) -> list[str]:
        if request.source_id != ALL_SOURCES:
            return [request.source_id]
        configured = [source.id for source in config.enabled_sources()] if config else []
        # The built-in source has no entry in the file, so "everything" must
        # name it itself; it is cheap and does nothing when nothing changed.
        return [*configured, FORM_SOURCE_ID] if self._has_forms() else configured

    def _has_forms(self) -> bool:
        forms = getattr(self._container, "forms", None)
        if forms is None:
            return False
        try:
            return bool(forms.list()) or bool(self._container.store.ids_for_source(FORM_SOURCE_ID))
        except Exception:
            logger.exception("could not look for manual records")
            return False


def main() -> None:  # pragma: no cover -- the container's entrypoint
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from kb.config import Settings
    from kb.container import build

    settings = Settings.from_env()
    container = build(settings)
    check = None
    if settings.summarizer_configured:
        from kb.container import build_summarizer

        check = build_summarizer(settings).check
    try:
        Scheduler(
            container, sources_file=Path(settings.sources_file), check_summarizer=check
        ).run_forever()
    finally:
        container.close()


if __name__ == "__main__":  # pragma: no cover
    main()
