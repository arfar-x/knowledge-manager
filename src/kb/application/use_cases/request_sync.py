"""Ask the scheduler to sync, or to forget a source's kept text.

The console cannot do either itself -- it holds no source credentials and never
writes the catalog (FR-ADM-04) -- so what it does is write a request down
(FR-SCH-11). This is the one place that decides what a valid request is.
"""

from __future__ import annotations

from typing import Collection

from kb.application.ports.clock import Clock
from kb.sources_config import FORM_SOURCE_ID
from kb.application.ports.sync_queue import (
    ALL_SOURCES,
    RequestKind,
    RequestStatus,
    SyncQueue,
    SyncRequest,
)

MODES = ("incremental", "full")

#: The review actions a decision request may carry (FR-COR-02).
ACTIONS = ("accept", "reject", "correct")


class InvalidRequest(ValueError):
    """The request cannot be queued; the message says why, for the operator."""


class RequestSync:
    def __init__(self, queue: SyncQueue, clock: Clock) -> None:
        self._queue = queue
        self._clock = clock

    def sync(
        self,
        *,
        source_id: str,
        known_sources: Collection[str],
        mode: str = "incremental",
        dry_run: bool = False,
        forced: bool = False,
        requested_by: str = "admin",
    ) -> int:
        if mode not in MODES:
            raise InvalidRequest(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
        if source_id != ALL_SOURCES and source_id not in known_sources:
            raise InvalidRequest(f"no source with id {source_id!r}")
        if forced and dry_run:
            # A dry run makes no model calls; forcing re-summarization of
            # documents it will not write would promise something it cannot do.
            raise InvalidRequest("a dry run cannot be forced: it summarizes nothing")
        return self._enqueue(
            SyncRequest(
                kind=RequestKind.SYNC,
                source_id=source_id,
                mode=mode,
                dry_run=dry_run,
                forced=forced,
                requested_by=requested_by,
            )
        )

    def purge_content(
        self, *, source_id: str, known_sources: Collection[str], requested_by: str = "admin"
    ) -> int:
        if source_id not in known_sources:
            raise InvalidRequest(f"no source with id {source_id!r}")
        return self._enqueue(
            SyncRequest(kind=RequestKind.PURGE_CONTENT, source_id=source_id, requested_by=requested_by)
        )

    def retire_source(
        self, *, source_id: str, sources_with_entries: Collection[str], requested_by: str = "admin"
    ) -> int:
        """Ask for a source's entries to be soft-deleted. Only a source that has
        live entries can be retired -- there is nothing to do for one that has
        none, and saying so beats queueing a no-op."""
        if source_id not in sources_with_entries:
            raise InvalidRequest(f"no live entries come from {source_id!r}")
        return self._enqueue(
            SyncRequest(kind=RequestKind.RETIRE_SOURCE, source_id=source_id, requested_by=requested_by)
        )

    def publish_forms(self, *, requested_by: str = "admin") -> int:
        """Ask for the manual records to be brought into the catalog: a full
        pass over the built-in source, which is tiny and costs nothing when
        nothing changed. A full one, because only a full pass notices a record
        that was deleted."""
        return self._enqueue(
            SyncRequest(
                kind=RequestKind.SYNC,
                source_id=FORM_SOURCE_ID,
                mode="full",
                requested_by=requested_by,
            )
        )

    def review_fact(
        self,
        *,
        fact_key: str,
        action: str,
        instructions: str | None = None,
        requested_by: str = "admin",
    ) -> int:
        """Ask the scheduler to carry one review decision out (FR-COR-02):
        the console writes this queue and nothing generated -- accept, reject
        or correct on a fact. A correction's instructions travel in the
        payload, are used for exactly one re-extraction round, and are blanked
        when the request finishes (FR-COR-03)."""
        if action not in ACTIONS:
            raise InvalidRequest(f"action must be one of {', '.join(ACTIONS)}, not {action!r}")
        if action == "correct" and not (instructions or "").strip():
            raise InvalidRequest("a correction needs instructions: what should the fact say?")
        payload: dict[str, object] = {"fact_key": fact_key, "action": action}
        if instructions is not None:
            payload["instructions"] = instructions
        return self._enqueue(
            SyncRequest(
                kind=RequestKind.REVIEW_FACT,
                source_id=ALL_SOURCES,
                payload=payload,
                requested_by=requested_by,
            )
        )

    def cancel(self, request_id: int) -> bool:
        return self._queue.cancel(request_id, at=self._clock.now())

    def _enqueue(self, request: SyncRequest) -> int:
        # Pressing the button twice must not do the work twice: an identical
        # request already waiting is the answer. The payload is part of
        # "identical" -- two review decisions on different facts are two
        # requests, not one -- while sync requests, which carry none, keep
        # deduping exactly as before.
        for waiting in self._queue.list_requests(statuses=[RequestStatus.QUEUED], limit=200):
            if (
                waiting.kind, waiting.source_id, waiting.mode, waiting.dry_run, waiting.forced,
                waiting.payload,
            ) == (
                request.kind, request.source_id, request.mode, request.dry_run,
                request.forced, request.payload,
            ):
                return waiting.id
        return self._queue.enqueue(request, at=self._clock.now())
