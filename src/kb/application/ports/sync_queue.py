"""Work the admin console asks the scheduler to do (FR-SCH-11).

The console holds no source credentials and never writes the catalog, so it
cannot sync anything itself. It writes a request here; the scheduler, which has
both, picks requests up one at a time.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class RequestKind(str, Enum):
    SYNC = "sync"
    PURGE_CONTENT = "purge_content"
    #: Soft-delete everything a source produced. For a source that is gone from
    #: the configuration: nothing else would ever retire its entries.
    RETIRE_SOURCE = "retire_source"
    #: A review decision on generated data (FR-COR-02): the console's accept /
    #: reject / correct on a fact, carried here because the console may write
    #: this queue and nothing else. The payload names the fact, the action and
    #: (for a correct) the one-shot instructions.
    REVIEW_FACT = "review_fact"


class RequestStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


#: Stands for "every enabled source" in a request.
ALL_SOURCES = "*"


class SyncRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int = 0
    kind: RequestKind = RequestKind.SYNC
    source_id: str = Field(min_length=1)
    #: "incremental" or "full"; unused by a purge.
    mode: str | None = None
    dry_run: bool = False
    forced: bool = False
    status: RequestStatus = RequestStatus.QUEUED
    requested_at: datetime | None = None
    requested_by: str = "admin"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    run_ids: tuple[int, ...] = ()
    error: str | None = None
    #: What the request carries beyond its kind and source: for a review
    #: decision, the fact key, the action and the one-shot instructions
    #: (FR-COR-02). The scheduler blanks the instructions once they have run
    #: (FR-COR-03), so this is never a place instructions persist.
    payload: dict | None = None


@runtime_checkable
class SyncQueue(Protocol):
    def enqueue(self, request: SyncRequest, *, at: datetime) -> int: ...

    def claim_next(self, *, at: datetime) -> SyncRequest | None:
        """Take the oldest queued request and mark it running."""
        ...

    def finish_request(
        self,
        request_id: int,
        *,
        at: datetime,
        status: RequestStatus,
        run_ids: Sequence[int] = (),
        error: str | None = None,
    ) -> None: ...

    def cancel(self, request_id: int, *, at: datetime) -> bool:
        """Cancel a request that has not started, or one that is running: the
        scheduler polls this while a long run works and stops at its next
        checkpoint. False when it has already finished."""
        ...

    def is_cancelled(self, request_id: int) -> bool:
        """Whether this request was cancelled -- the scheduler's polling half of
        `cancel`, so a cancellation reaches a run in progress."""
        ...

    def list_requests(
        self, *, statuses: Sequence[RequestStatus] | None = None, limit: int = 50
    ) -> list[SyncRequest]: ...

    def fail_running(self, *, at: datetime, error: str) -> int:
        """At startup: requests left `running` by a scheduler that died."""
        ...

    def blank_payload(self, request_id: int, key: str) -> None:
        """Remove one key from a request's payload once it has run. A
        correction's instructions are used one round and then blanked, so the
        text never persists into later re-extractions (FR-COR-03)."""
        ...
