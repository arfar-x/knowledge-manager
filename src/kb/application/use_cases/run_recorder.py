"""Write a run's history at both ends, without ever breaking the run.

The scheduler and the CLI both sync, and both must leave the same record
(FR-SCH-08, FR-CLI-06). This is the one place that knows how: begin before the
work, end after it, and never let a failure to *write the history* take the work
down with it -- losing a run's record is bad; losing the run over it is worse.
"""

from __future__ import annotations

import logging
from typing import Mapping, Sequence

from kb.application.ports.clock import Clock
from kb.application.ports.run_log import RunLog
from kb.domain.runs import RunStatus, Trigger

logger = logging.getLogger("kb.runs")


class RunRecorder:
    def __init__(self, runs: RunLog | None, clock: Clock) -> None:
        #: None when nothing keeps history (a bare test double): every call is
        #: then a no-op rather than a branch at each call site.
        self._runs = runs
        self._clock = clock

    def begin(
        self,
        *,
        source_id: str,
        mechanism: str,
        triggered_by: Trigger,
        mode: str | None = None,
        dry_run: bool = False,
        forced: bool = False,
        docs_total: int | None = None,
    ) -> int | None:
        if self._runs is None:
            return None
        try:
            return self._runs.start_run(
                source_id=source_id,
                mechanism=mechanism,
                started_at=self._clock.now(),
                triggered_by=triggered_by,
                mode=mode,
                dry_run=dry_run,
                forced=forced,
                docs_total=docs_total,
            )
        except Exception:
            logger.exception("could not record the start of a run")
            return None

    def end(
        self,
        run_id: int | None,
        *,
        counts: Mapping[str, int] | None = None,
        rejected: Sequence[str] = (),
        checkpoint: str | None = None,
        error: str | None = None,
        status: RunStatus | None = None,
    ) -> None:
        if self._runs is None or run_id is None:
            return
        try:
            self._runs.finish_run(
                run_id,
                finished_at=self._clock.now(),
                counts=counts or {},
                rejected=rejected,
                checkpoint=checkpoint,
                error=error,
                status=status,
            )
        except Exception:
            logger.exception("could not record the end of run %s", run_id)

    def note(self, run_id: int | None, text: str) -> None:
        """One line in the run's own log (FR-ADM-23). Losing a line is bad;
        losing the run over one is worse, so a failure here is only logged."""
        if self._runs is None or run_id is None:
            return
        try:
            self._runs.append_lines(run_id, [text])
        except Exception:
            logger.exception("could not record a log line for run %s", run_id)


class LineCollector:
    """Buffers a run's log lines and writes them in batches, so a thousand
    documents do not become a thousand round trips in the middle of the sync
    (FR-ADM-23). The tail is the caller's to flush, at the end either way."""

    def __init__(self, runs: RunLog | None, run_id: int | None, *, flush_every: int = 25) -> None:
        self._runs = runs
        self._run_id = run_id
        self._flush_every = flush_every
        self._buffer: list[str] = []

    def __call__(self, text: str) -> None:
        self._buffer.append(text)
        if len(self._buffer) >= self._flush_every:
            self.flush()

    def flush(self) -> None:
        lines, self._buffer = self._buffer, []
        if not lines or self._runs is None or self._run_id is None:
            return
        try:
            self._runs.append_lines(self._run_id, lines)
        except Exception:
            logger.exception("could not record the log lines of run %s", self._run_id)
