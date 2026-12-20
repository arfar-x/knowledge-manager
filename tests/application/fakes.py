"""In-memory stand-ins for every port.

The point of the hexagonal split is that the use cases can be proven before any
database or HTTP client exists, so these fakes are the only infrastructure the
application tests need. The store's `search` is a deliberately crude substring
match: it must rank plausibly, not replicate Postgres -- ranking quality is the
Postgres adapter's own test.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Iterator, Mapping, Sequence

from kb.application.ports.code_graph_store import (
    CodeRebuildReport,
    ConsumerHit,
    FactWriteReport,
    ProjectGraph,
    ReviewRow,
)
from kb.application.ports.entry_store import ContentSlice
from kb.application.ports.extractor import ExtractionDraft
from kb.application.ports.form_records import FormRecord
from kb.application.ports.graph_store import Neighbor, NodeCounts, RebuildReport, TopNode
from kb.application.ports.heartbeat import Heartbeat
from kb.application.ports.knowledge_source import SourceDocument
from kb.application.ports.run_log import RunRecord, RunStats
from kb.application.ports.sync_queue import RequestStatus, SyncRequest
from kb.application.ports.summarizer import SummaryDraft
from kb.domain.content import RawContent
from kb.domain.code_graph import (
    CodeEdge,
    CodeMapDraft,
    CodeNode,
    ContractGrade,
    Decision,
    DecisionAction,
    FactDraft,
    RepoMap,
    cross_repo_edges,
    fact_key,
    normalize_path,
)
from kb.domain.entry import Entry, EntryType
from kb.domain.graph import Chunk, Edge, Extraction
from kb.domain.merge import Override
from kb.domain.runs import INTERRUPTED, RunStatus, Trigger, final_status
from kb.domain.text import normalize, normalize_all
from kb.domain.visibility import Caller, SourceAccess
from kb.sources_config import GitLabProject


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, delta) -> None:
        self._now = self._now + delta


class FakeEntryStore:
    def __init__(self) -> None:
        self.entries: dict[str, Entry] = {}
        self.overrides: dict[str, Override] = {}
        self.misses: list[tuple[str, datetime]] = []
        self.refresh_queue: dict[str, dict] = {}
        self.checkpoints: dict[str, str | None] = {}
        #: entry id -> (text as stored, the version it was read at)
        self.contents: dict[str, tuple[RawContent, str | None]] = {}
        self.upserts = 0
        self.touches = 0
        #: source id -> who may see it (empty groups and roles = unrestricted);
        #: no key = invisible, as in the real table. `upsert` adds an
        #: unrestricted row for a new source, standing in for the scheduler
        #: having recorded it first.
        self.visibility: dict[str, SourceAccess] = {}

    # -- reads -------------------------------------------------------------
    def get(self, entry_id: str) -> Entry | None:
        return self.entries.get(entry_id)

    def _visible(self, entry: Entry, caller: Caller) -> bool:
        if caller.operator:
            return True
        access = self.visibility.get(entry.source_id)
        return access is not None and caller.can_see(access)

    def get_visible(self, entry_id: str, caller: Caller) -> Entry | None:
        entry = self.entries.get(entry_id)
        return entry if entry is not None and self._visible(entry, caller) else None

    def apply_visibility(self, visibility_by_source, *, at) -> None:
        for source_id, access in visibility_by_source.items():
            self.visibility[source_id] = access
        for source_id in list(self.visibility):
            if source_id not in visibility_by_source and not self.ids_for_source(source_id):
                del self.visibility[source_id]

    def source_access(self) -> dict[str, SourceAccess]:
        return dict(self.visibility)

    def get_many(self, entry_ids: Sequence[str]) -> dict[str, Entry]:
        return {i: self.entries[i] for i in entry_ids if i in self.entries}

    def get_override(self, entry_id: str) -> Override | None:
        return self.overrides.get(entry_id)

    def get_overrides(self, entry_ids: Sequence[str]) -> dict[str, Override]:
        return {i: self.overrides[i] for i in entry_ids if i in self.overrides}

    def ids_for_source(self, source_id: str, *, include_deleted: bool = False) -> set[str]:
        return {
            entry.id
            for entry in self.entries.values()
            if entry.source_id == source_id and (include_deleted or entry.deleted_at is None)
        }

    def search(
        self,
        normalized_query: str,
        *,
        types: Sequence[EntryType] | None = None,
        tags: Sequence[str] | None = None,
        limit: int = 30,
        caller: Caller,
    ) -> list[str]:
        terms = [t for t in normalized_query.split() if t]
        scored: list[tuple[int, str]] = []
        for entry in self.entries.values():
            if entry.deleted_at is not None:
                continue
            if not self._visible(entry, caller):
                continue
            if types and entry.type not in types:
                continue
            if tags and not set(tags) & set(entry.tags):
                continue
            haystack = " ".join(
                [
                    normalize_all(entry.title),
                    normalize_all(entry.summary),
                    normalize_all(entry.keywords),
                    normalize_all(entry.aliases),
                    normalize_all(entry.tags),
                ]
            )
            # Title matches count double, the same bias the real adapter's
            # weighting has.
            title = normalize_all(entry.title)
            score = sum(term in haystack for term in terms) + sum(term in title for term in terms)
            if score:
                scored.append((score, entry.id))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        return [entry_id for _, entry_id in scored[:limit]]

    # -- writes ------------------------------------------------------------
    def upsert(self, entry: Entry) -> None:
        self.visibility.setdefault(entry.source_id, SourceAccess())
        self.entries[entry.id] = entry
        self.upserts += 1

    def touch(self, entry_id: str, *, at: datetime, source_version: str | None = None) -> None:
        entry = self.entries[entry_id]
        self.entries[entry_id] = entry.model_copy(
            update={"last_seen_at": at, "source_version": source_version or entry.source_version}
        )
        self.touches += 1

    def mark_missing(self, entry_ids: Iterable[str], *, at: datetime) -> int:
        changed = 0
        for entry_id in entry_ids:
            entry = self.entries.get(entry_id)
            if entry is None or entry.deleted_at is not None:
                continue
            self.entries[entry_id] = entry.model_copy(update={"deleted_at": at})
            self.contents.pop(entry_id, None)
            changed += 1
        return changed

    def revive(self, entry_id: str) -> None:
        self.entries[entry_id] = self.entries[entry_id].model_copy(update={"deleted_at": None})

    # -- raw content -------------------------------------------------------
    def put_content(self, entry_id: str, content: RawContent, *, source_version: str | None) -> bool:
        if entry_id not in self.entries:
            raise KeyError(entry_id)  # the real table's foreign key
        if self.contents.get(entry_id) == (content, source_version):
            return False
        self.contents[entry_id] = (content, source_version)
        return True

    def delete_content(self, entry_id: str) -> None:
        self.contents.pop(entry_id, None)

    def purge_content(self, source_id: str) -> int:
        doomed = [i for i in self.contents if self.entries[i].source_id == source_id]
        for entry_id in doomed:
            del self.contents[entry_id]
        return len(doomed)

    def read_content(self, entry_id: str, *, offset: int, limit: int) -> ContentSlice | None:
        if entry_id not in self.contents:
            return None
        content, version = self.contents[entry_id]
        return ContentSlice(
            text=content.text[offset : offset + limit],
            offset=offset,
            total_chars=len(content.text),
            truncated=content.truncated,
            original_bytes=content.original_bytes,
            source_version=version,
        )

    def content_ids(self, entry_ids: Sequence[str]) -> set[str]:
        return {i for i in entry_ids if i in self.contents}

    def log_miss(self, query: str, *, at: datetime) -> None:
        self.misses.append((query, at))

    def set_override(self, override: Override) -> None:
        self.overrides[override.entry_id] = override

    def clear_override(self, entry_id: str) -> None:
        self.overrides.pop(entry_id, None)

    # -- lazy refresh ------------------------------------------------------
    def queue_refresh(self, entry_id: str, *, at: datetime) -> None:
        self.refresh_queue.setdefault(entry_id, {"requested_at": at, "attempts": 0})

    def take_refresh_batch(self, *, limit: int = 20, max_attempts: int = 5) -> list[str]:
        ready = [
            (entry_id, state)
            for entry_id, state in self.refresh_queue.items()
            if state["attempts"] < max_attempts
        ]
        ready.sort(key=lambda pair: pair[1]["requested_at"])
        taken = []
        for entry_id, state in ready[:limit]:
            state["attempts"] += 1
            taken.append(entry_id)
        return taken

    def finish_refresh(self, entry_id: str, *, error: str | None = None) -> None:
        if error is None:
            self.refresh_queue.pop(entry_id, None)
        elif entry_id in self.refresh_queue:
            self.refresh_queue[entry_id]["last_error"] = error

    # -- checkpoints and run history ---------------------------------------
    def get_checkpoint(self, source_id: str) -> str | None:
        return self.checkpoints.get(source_id)

    def set_checkpoint(self, source_id: str, cursor_value: str | None) -> None:
        self.checkpoints[source_id] = cursor_value



class FakeSummarizer:
    """Counts its calls, because "an unchanged sync makes zero model calls" is
    the property most worth protecting."""

    def __init__(self, drafts: dict[str, SummaryDraft] | None = None) -> None:
        self.calls: list[str] = []
        self._drafts = drafts or {}

    def draft(self, document: SourceDocument) -> SummaryDraft:
        self.calls.append(document.external_id)
        if document.external_id in self._drafts:
            return self._drafts[document.external_id]
        return SummaryDraft(
            title={"en": document.title},
            summary={"en": document.body[:120]},
            keywords=tuple(normalize(document.title).split()[:5]),
        )


class FakeGraphStore:
    """The derived graph layer in memory, keyed the way the tables are.

    Visibility is not copied here: neighbors consult the entry store, the
    same single source of truth the SQL joins against, so a chunk or an
    edge is visible exactly when its entry's source is (FR-CHK-06).
    """

    def __init__(self, entries: "FakeEntryStore") -> None:
        self._entries = entries
        self.chunks: dict[str, tuple[Chunk, ...]] = {}
        self.edges: list[Edge] = []
        self.extractions: dict[tuple[str, str, str], Extraction] = {}

    # -- write side ----------------------------------------------------------
    def put_chunks(self, entry_id: str, chunks) -> None:  # noqa: ANN001 - port shape
        if chunks:
            self.chunks[entry_id] = tuple(chunks)
        else:
            self.chunks.pop(entry_id, None)

    def put_edges(self, prov_entry_id: str, edges) -> None:  # noqa: ANN001
        self.edges = [e for e in self.edges if e.prov_entry_id != prov_entry_id]
        self.edges.extend(edges)

    def drop_entry_graph(self, entry_ids) -> int:  # noqa: ANN001
        ids = set(entry_ids)
        had = bool(
            (ids & set(self.chunks))
            or any(e.subject_entry_id in ids or e.object_entry_id in ids or e.prov_entry_id in ids for e in self.edges)
            or any(k[0] in ids for k in self.extractions)
        )
        self.edges = [
            e for e in self.edges
            if e.subject_entry_id not in ids and e.object_entry_id not in ids and e.prov_entry_id not in ids
        ]
        for entry_id in ids:
            self.chunks.pop(entry_id, None)
        for key in [k for k in self.extractions if k[0] in ids]:
            del self.extractions[key]
        return int(had)

    def put_extraction(self, extraction: Extraction) -> None:
        self.extractions[(extraction.entry_id, extraction.content_hash, extraction.vocab_version)] = extraction

    def get_extraction(self, entry_id: str, content_hash: str, vocab_version: str):
        return self.extractions.get((entry_id, content_hash, vocab_version))

    def prune_stale_extractions(self, entry_id: str, *, content_hash: str, vocab_version: str) -> int:
        stale = [
            key for key in self.extractions
            if key[0] == entry_id and (key[1] != content_hash or key[2] != vocab_version)
        ]
        for key in stale:
            del self.extractions[key]
        return len(stale)

    # -- read side -----------------------------------------------------------
    def _visible_entry(self, entry_id: str, caller) -> Entry | None:  # noqa: ANN001
        entry = self._entries.get(entry_id)
        if entry is None or entry.deleted_at is not None:
            return None
        return entry if self._entries._visible(entry, caller) else None

    def top_nodes(self, *, limit: int, query: str | None = None):
        degrees: dict[str, int] = {}
        for edge in self.edges:
            for entry_id in (edge.subject_entry_id, edge.object_entry_id):
                if self._entries.get(entry_id) and self._entries.get(entry_id).deleted_at is None:
                    degrees[entry_id] = degrees.get(entry_id, 0) + 1
        ranked = sorted(degrees.items(), key=lambda pair: (-pair[1], pair[0]))
        if query:
            needle = query.casefold()

            def folded_titles(entry_id: str) -> list[str]:
                return [v.casefold() for v in self._entries.entries[entry_id].title.values()]

            ranked = [pair for pair in ranked if any(needle in t for t in folded_titles(pair[0]))]
            # Exact title matches rank before partial ones (FR-GRV-05); the
            # sort is stable, so connectivity order holds within each group.
            ranked.sort(key=lambda pair: all(t != needle for t in folded_titles(pair[0])))
        return tuple(
            TopNode(
                entry_id=entry_id,
                title=dict(self._entries.entries[entry_id].title),
                degree=degree,
            )
            for entry_id, degree in ranked[:limit]
        )

    def neighbors(self, entry_id: str, *, kinds=None, limit: int, offset: int = 0, caller):  # noqa: ANN001
        found: list[Neighbor] = []
        skipped = 0
        for edge in sorted(self.edges, key=lambda e: (e.kind, e.subject_entry_id, e.object_entry_id)):
            if kinds and edge.kind not in kinds:
                continue
            if edge.subject_entry_id == entry_id:
                direction, other = "out", edge.object_entry_id
            elif edge.object_entry_id == entry_id:
                direction, other = "in", edge.subject_entry_id
            else:
                continue
            # Both endpoints visible, or the edge does not exist for this
            # caller (FR-REL-06); a deleted endpoint's edge is never served.
            if self._visible_entry(edge.subject_entry_id, caller) is None:
                continue
            if self._visible_entry(other, caller) is None:
                continue
            if skipped < offset:  # paging: what earlier pages already served
                skipped += 1
                continue
            found.append(Neighbor(edge=edge, direction=direction, other_entry_id=other))
            if len(found) >= limit:
                break
        return tuple(found)

    def chunks_of(self, entry_id: str, *, limit: int):
        return tuple(self.chunks.get(entry_id, ()))[:limit]

    def node_counts(self, entry_id: str):
        if self._entries.get(entry_id) is None:
            return None
        touching = sum(
            1 for e in self.edges if entry_id in (e.subject_entry_id, e.object_entry_id)
        )
        return NodeCounts(chunks=len(self.chunks.get(entry_id, ())), edges=touching)

    def rebuild_all(self) -> RebuildReport:
        entries = skipped = edges = 0
        seen: set[tuple] = set()
        rebuilt: list[Edge] = []
        for (entry_id, content_hash, _vocab), extraction in self.extractions.items():
            entry = self._entries.get(entry_id)
            if entry is None or entry.deleted_at is not None or entry.content_hash != content_hash:
                skipped += 1
                continue
            entries += 1
            for edge in extraction.triples:
                key = (edge.kind, edge.subject_entry_id, edge.object_entry_id,
                       edge.prov_entry_id, edge.prov_position)
                if key in seen:
                    continue
                seen.add(key)
                rebuilt.append(edge)
        self.edges = rebuilt
        return RebuildReport(entries=entries, edges=len(rebuilt), skipped=skipped)


class FakeRelationExtractor:
    """Programmed per document, counting calls -- the same contract
    `FakeSummarizer` keeps for the summarizer. `errors` names the documents
    it fails on, so one bad document can be proven not to poison the run."""

    def __init__(
        self,
        drafts: dict[str, ExtractionDraft] | None = None,
        *,
        error: str | None = None,
        errors_on: set[str] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self._drafts = drafts or {}
        self._error = error
        self._errors_on = errors_on or set()

    def extract(self, document: SourceDocument, vocabulary, *, chunks=(), candidates=()):  # noqa: ANN001, ANN002
        self.calls.append(document.external_id)
        self.last_candidates = candidates
        if self._error or document.external_id in self._errors_on:
            raise RuntimeError(self._error or "endpoint said no")
        if document.external_id in self._drafts:
            return self._drafts[document.external_id]
        return ExtractionDraft()


class FakeKnowledgeSource:
    def __init__(
        self,
        source_id: str,
        documents: Sequence[SourceDocument],
        checkpoint: str | None = None,
        projects: Sequence[GitLabProject] = (),
        estimate: int | None = None,
    ) -> None:
        self._source_id = source_id
        self._documents = list(documents)
        self._checkpoint = checkpoint
        self._projects = tuple(projects)
        self._estimate = estimate

    @property
    def source_id(self) -> str:
        return self._source_id

    def estimate_total(self) -> int | None:
        return self._estimate

    def effective_projects(self) -> tuple[GitLabProject, ...]:
        return self._projects

    def changed_since(self, checkpoint: str | None) -> Iterator[SourceDocument]:
        yield from self._documents

    def list_all(self) -> Iterator[SourceDocument]:
        yield from self._documents

    def fetch(self, external_id: str) -> SourceDocument | None:
        for document in self._documents:
            if document.external_id == external_id:
                return document
        return None

    def checkpoint(self) -> str | None:
        return self._checkpoint



class FakeRunLog:
    """Run history in a list, behaving like the Postgres one where it matters:
    a run exists from `start_run`, and its status is derived when it ends."""

    def __init__(self) -> None:
        self.runs: list[RunRecord] = []
        self.lines: dict[int, list[str]] = {}

    def _replace(self, run_id: int, **changes) -> None:
        for index, run in enumerate(self.runs):
            if run.id == run_id:
                self.runs[index] = run.model_copy(update=changes)
                return
        raise KeyError(run_id)

    def start_run(
        self,
        *,
        source_id: str,
        mechanism: str,
        started_at: datetime,
        triggered_by: Trigger = Trigger.SCHEDULED,
        mode: str | None = None,
        dry_run: bool = False,
        forced: bool = False,
        docs_total: int | None = None,
    ) -> int:
        run_id = len(self.runs) + 1
        self.runs.append(
            RunRecord(
                id=run_id, source_id=source_id, mechanism=mechanism, status=RunStatus.RUNNING,
                triggered_by=triggered_by, mode=mode, dry_run=dry_run, forced=forced,
                started_at=started_at, docs_total=docs_total,
            )
        )
        return run_id

    def finish_run(
        self,
        run_id: int,
        *,
        finished_at: datetime,
        counts: Mapping[str, int],
        rejected: Sequence[str] = (),
        checkpoint: str | None = None,
        error: str | None = None,
        status: RunStatus | None = None,
    ) -> None:
        numbers = {
            name: int(counts.get(name, 0))
            for name in (
                "seen", "created", "updated", "unchanged", "revived", "missing",
                "summarized", "content_stored", "content_purged",
            )
        }
        self._replace(
            run_id,
            finished_at=finished_at,
            status=status if status is not None else final_status(error=error, rejected=rejected),
            rejected=tuple(rejected),
            checkpoint=checkpoint,
            error=error,
            **numbers,
        )

    def close_interrupted(self, *, at: datetime) -> int:
        stale = [run.id for run in self.runs if run.status is RunStatus.RUNNING]
        for run_id in stale:
            self._replace(run_id, status=RunStatus.INTERRUPTED, finished_at=at, error=INTERRUPTED)
        return len(stale)

    def append_lines(self, run_id: int, lines: Sequence[str]) -> None:
        self.lines.setdefault(run_id, []).extend(lines)

    def run_lines(self, run_id: int) -> list[str]:
        return list(self.lines.get(run_id, []))

    def last_full_seen(self, source_id: str, *, excluding_run: int) -> int | None:
        seen = [
            run.seen
            for run in self.runs
            if run.source_id == source_id
            and run.mechanism == "full_scrape"
            and run.status is not RunStatus.RUNNING
            and run.id != excluding_run
        ]
        return max(seen) if seen else None

    def running_sources(self) -> set[str]:
        return {run.source_id for run in self.runs if run.status is RunStatus.RUNNING}

    def last_scheduled(self) -> dict[str, datetime]:
        latest: dict[str, datetime] = {}
        for run in self.runs:
            if run.triggered_by is not Trigger.SCHEDULED or run.dry_run:
                continue
            if run.status is RunStatus.RUNNING:
                continue
            key = f"{run.mechanism}:{run.source_id}"
            if key not in latest or run.started_at > latest[key]:
                latest[key] = run.started_at
        return latest

    def list_runs(
        self,
        *,
        source_id: str | None = None,
        statuses: Sequence[RunStatus] | None = None,
        mode: str | None = None,
        before_id: int | None = None,
        limit: int = 50,
    ) -> list[RunRecord]:
        found = [
            run
            for run in reversed(self.runs)
            if (source_id is None or run.source_id == source_id)
            and (statuses is None or run.status in statuses)
            and (mode is None or mode in (run.mode, run.mechanism))
            and (before_id is None or run.id < before_id)
        ]
        return found[:limit]

    def get_run(self, run_id: int) -> RunRecord | None:
        return next((run for run in self.runs if run.id == run_id), None)

    def latest_per_source(self) -> dict[str, RunRecord]:
        latest: dict[str, RunRecord] = {}
        for run in self.runs:  # in order, so a later run replaces an earlier one
            latest[run.source_id] = run
        return latest

    def run_stats(self, *, since: datetime) -> RunStats:
        recent = [run for run in self.runs if run.started_at >= since]
        count = lambda status: sum(1 for run in recent if run.status is status)  # noqa: E731
        return RunStats(
            runs=len(recent),
            succeeded=count(RunStatus.SUCCESS),
            warned=count(RunStatus.WARNING),
            failed=count(RunStatus.ERROR),
            running=count(RunStatus.RUNNING),
        )


class FakeSyncQueue:
    def __init__(self) -> None:
        self.requests: list[SyncRequest] = []

    def _replace(self, request_id: int, **changes) -> None:
        for index, request in enumerate(self.requests):
            if request.id == request_id:
                self.requests[index] = request.model_copy(update=changes)
                return
        raise KeyError(request_id)

    def enqueue(self, request: SyncRequest, *, at: datetime) -> int:
        request_id = len(self.requests) + 1
        self.requests.append(
            request.model_copy(
                update={"id": request_id, "requested_at": at, "status": RequestStatus.QUEUED}
            )
        )
        return request_id

    def claim_next(self, *, at: datetime) -> SyncRequest | None:
        for request in self.requests:
            if request.status is RequestStatus.QUEUED:
                self._replace(request.id, status=RequestStatus.RUNNING, started_at=at)
                return next(r for r in self.requests if r.id == request.id)
        return None

    def finish_request(
        self, request_id: int, *, at: datetime, status: RequestStatus,
        run_ids: Sequence[int] = (), error: str | None = None,
    ) -> None:
        self._replace(request_id, status=status, finished_at=at, run_ids=tuple(run_ids), error=error)

    def cancel(self, request_id: int, *, at: datetime) -> bool:
        request = next((r for r in self.requests if r.id == request_id), None)
        if request is None or request.status not in (RequestStatus.QUEUED, RequestStatus.RUNNING):
            return False
        self._replace(request_id, status=RequestStatus.CANCELLED, finished_at=at)
        return True

    def is_cancelled(self, request_id: int) -> bool:
        request = next((r for r in self.requests if r.id == request_id), None)
        return request is not None and request.status is RequestStatus.CANCELLED

    def list_requests(
        self, *, statuses: Sequence[RequestStatus] | None = None, limit: int = 50
    ) -> list[SyncRequest]:
        found = [r for r in reversed(self.requests) if statuses is None or r.status in statuses]
        return found[:limit]

    def fail_running(self, *, at: datetime, error: str) -> int:
        stuck = [r.id for r in self.requests if r.status is RequestStatus.RUNNING]
        for request_id in stuck:
            self._replace(request_id, status=RequestStatus.FAILED, finished_at=at, error=error)
        return len(stuck)

    def blank_payload(self, request_id: int, key: str) -> None:
        request = next((r for r in self.requests if r.id == request_id), None)
        if request is None or request.payload is None or key not in request.payload:
            return
        payload = dict(request.payload)
        del payload[key]
        self._replace(request_id, payload=payload or None)


class FakeHeartbeats:
    def __init__(self) -> None:
        self.beats: list[Heartbeat] = []

    def beat(self, heartbeat: Heartbeat) -> None:
        self.beats.append(heartbeat)

    def last_beat(self) -> Heartbeat | None:
        return self.beats[-1] if self.beats else None


class FakeSourcesFile:
    """kb-sources.yaml in memory, with the same fingerprinting rule as the real one."""

    def __init__(self, text: str = "", *, writable: bool = True) -> None:
        self.text = text
        self._writable = writable
        self.writes = 0

    @staticmethod
    def _etag(text: str) -> str:
        import hashlib

        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]

    def snapshot(self):
        from kb.application.ports.source_files import FileSnapshot

        return FileSnapshot(text=self.text, etag=self._etag(self.text))

    def writable(self) -> bool:
        return self._writable

    def write(self, text: str, *, expected_etag: str):
        from kb.application.ports.source_files import FileChanged, FileNotWritable, FileSnapshot

        if not self._writable:
            raise FileNotWritable("read-only")
        if self._etag(self.text) != expected_etag:
            raise FileChanged("changed")
        self.text = text
        self.writes += 1
        return FileSnapshot(text=text, etag=self._etag(text))


class FakeSourceHistory:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self._origins: dict[str, str] = {}

    def record(self, *, action, source_id, actor, at, before_text, after_text, diff, after_hash) -> int:
        self.rows.append(
            dict(id=len(self.rows) + 1, action=action, source_id=source_id, actor=actor, at=at,
                 before_text=before_text, after_text=after_text, diff=diff, after_hash=after_hash)
        )
        return len(self.rows)

    def last_hash(self):
        return self.rows[-1]["after_hash"] if self.rows else None

    def last_text(self):
        return self.rows[-1]["after_text"] if self.rows else None

    def revisions(self, *, limit: int = 50):
        from kb.application.ports.source_history import Revision

        return [
            Revision(**{k: r[k] for k in ("id", "action", "source_id", "actor", "at", "diff")})
            for r in reversed(self.rows)
        ][:limit]

    def mirror(self, config, *, created, at) -> None:
        keep = {s.id for s in config.sources}
        self._origins = {k: v for k, v in self._origins.items() if k in keep}
        for source in config.sources:
            self._origins.setdefault(source.id, "ui" if source.id in created else "yaml")

    def origins(self):
        return dict(self._origins)


class FakeFormRecords:
    def __init__(self) -> None:
        self.records: dict[str, FormRecord] = {}

    def list(self):
        return sorted(self.records.values(), key=lambda r: r.slug)

    def get(self, slug: str):
        return self.records.get(slug)

    def create(self, record, *, at):
        saved = record.model_copy(update={"revision": 1, "created_at": at, "updated_at": at})
        self.records[record.slug] = saved
        return saved

    def update(self, record, *, at):
        if record.slug not in self.records:
            raise LookupError(record.slug)
        saved = record.model_copy(
            update={"revision": self.records[record.slug].revision + 1, "updated_at": at}
        )
        self.records[record.slug] = saved
        return saved

    def delete(self, slug: str) -> bool:
        return self.records.pop(slug, None) is not None


class FakeCodeGateway:
    """The code layer's fetch door in memory: head commits and archives are
    staged up front, and every fetch is counted, so "an unchanged commit
    costs no fetch" is observed as the absence of calls."""

    def __init__(self) -> None:
        #: project -> head commit (None when the project has no commits)
        self.heads: dict[str, str | None] = {}
        #: (project, ref) -> archive bytes
        self.archives: dict[tuple[str, str], bytes] = {}
        self.fetches: list[tuple[str, str | None]] = []
        #: projects whose fetch fails -- one repo's outage is one repo's problem
        self.fail_for: set[str] = set()

    def head(self, project: str, *, ref: str | None = None) -> str | None:
        self.fetches.append((project, ref))
        if project in self.fail_for:
            raise RuntimeError(f"{project} is unreachable")
        return self.heads.get(project)

    def archive(self, project: str, *, ref: str) -> bytes:
        self.fetches.append((project, ref))
        if project in self.fail_for:
            raise RuntimeError(f"{project} is unreachable")
        if (project, ref) not in self.archives:
            raise KeyError(f"no archive staged for {project} at {ref}")
        return self.archives[(project, ref)]


class FakeCodeExtractor:
    """The extractor port in memory: drafts are staged per project, calls
    and failures are observable, and the tool itself never exists here."""

    def __init__(self, default: CodeMapDraft | None = None) -> None:
        #: project -> the draft extraction produces
        self.drafts: dict[str, CodeMapDraft] = {}
        self.default = default
        self.calls: list[tuple[str, str]] = []
        #: projects whose extraction fails -- reported and skipped, never fatal
        self.fail_for: set[str] = set()

    def extract(self, archive: bytes, *, project: str, commit: str) -> CodeMapDraft:
        self.calls.append((project, commit))
        if project in self.fail_for:
            raise RuntimeError(f"{project} could not be extracted")
        if project in self.drafts:
            return self.drafts[project]
        if self.default is not None:
            return self.default
        raise AssertionError(f"no draft staged for {project}")


class FakeCodeGraphStore:
    """The code layer in memory, split the way the port is: `replace_map`
    keeps the raw map (the rebuild source), `replace_graph` writes the rows
    the funnel resolved, and `rebuild_all` re-derives the whole layer from
    the maps alone -- through the same domain matching the real store runs,
    so a test sees one derivation, never two.

    Visibility is not copied here: reads consult the entry store's source
    access, the single source of truth the SQL predicates join against, so
    a row is visible exactly when its repository's source is (FR-CGR-06)."""

    def __init__(self, entries: "FakeEntryStore") -> None:
        self._entries = entries
        self.maps: dict[tuple[str, str], CodeMapDraft] = {}
        self.nodes: list[CodeNode] = []
        self.edges: list[CodeEdge] = []
        #: replace_map calls, in order: "unchanged commit, zero work" is the
        #: absence of entries here.
        self.replaced: list[tuple[str, str]] = []
        #: replace_graph calls, in order.
        self.graph_writes: list[tuple[str, str]] = []
        self.rebuilds = 0
        #: Facts by stable key, and the decisions beside them -- the human
        #: lens. A rebuild never touches either (FR-COR-01).
        self.facts: dict[str, FactDraft] = {}
        self.decisions: dict[tuple[str, str], Decision] = {}

    # -- write side ----------------------------------------------------------

    def replace_map(self, source_id, project_path, *, commit, draft) -> None:  # noqa: ANN001 - port shape
        self.maps[(source_id, project_path)] = draft
        self.replaced.append((source_id, project_path))

    def get_map_commit(self, source_id: str, project_path: str) -> str | None:
        draft = self.maps.get((source_id, project_path))
        return draft.commit if draft is not None else None

    def stored_maps(self) -> tuple[RepoMap, ...]:
        return tuple(
            RepoMap(source_id=s, project_path=p, draft=d)
            for (s, p), d in self.maps.items()
        )

    def replace_graph(self, source_id, project_path, *, commit, nodes, edges) -> None:  # noqa: ANN001 - port shape
        self.graph_writes.append((source_id, project_path))
        self.nodes = [
            n for n in self.nodes
            if (n.source_id, n.project_path) != (source_id, project_path)
        ]
        self.nodes.extend(nodes)
        # Only the project's OWN rows go with it. A cross edge pointing into
        # the project belongs to the calling repository -- its commit did not
        # change, so its rows are not rewritten (FR-CGR-01); a stale one
        # dangles harmlessly until its owner is re-indexed or the layer is
        # rebuilt.
        self.edges = [
            e for e in self.edges
            if (e.source_id, e.project_path) != (source_id, project_path)
        ]
        self.edges.extend(edges)

    def clear_project(self, source_id: str, project_path: str) -> int:
        self.maps.pop((source_id, project_path), None)
        before = len(self.nodes)
        self.nodes = [
            n for n in self.nodes
            if (n.source_id, n.project_path) != (source_id, project_path)
        ]
        self.edges = [
            e for e in self.edges
            if (e.source_id, e.project_path) != (source_id, project_path)
            and (e.to_source_id, e.to_project_path) != (source_id, project_path)
        ]
        return before - len(self.nodes)

    def rebuild_all(self) -> CodeRebuildReport:
        self.rebuilds += 1
        repos = [
            RepoMap(source_id=s, project_path=p, draft=d)
            for (s, p), d in self.maps.items()
        ]
        self.nodes = [
            CodeNode(
                source_id=s, project_path=p, node_key=n.node_key, kind=n.kind,
                label=n.label, evidence=n.evidence,
            )
            for (s, p), d in self.maps.items()
            for n in d.nodes
        ]
        self.edges = [
            CodeEdge(
                source_id=s, project_path=p, relation=e.relation, from_key=e.from_key,
                to_source_id=s, to_project_path=p, to_key=e.to_key,
                confidence=e.confidence, evidence=e.evidence,
            )
            for (s, p), d in self.maps.items()
            for e in d.edges
        ] + list(cross_repo_edges(repos))
        return CodeRebuildReport(
            projects=len(self.maps), nodes=len(self.nodes), edges=len(self.edges), skipped=0
        )

    # -- read side -----------------------------------------------------------

    def _visible(self, source_id: str, caller: Caller) -> bool:
        if caller.operator:
            return True
        access = self._entries.visibility.get(source_id)
        return access is not None and caller.can_see(access)

    def find_targets(self, query: str, *, caller: Caller, limit: int) -> tuple[CodeNode, ...]:
        hits: list[CodeNode] = []
        for n in self.nodes:
            if not self._visible(n.source_id, caller):
                continue
            if query == n.node_key or query == n.label or (
                n.kind == "endpoint" and normalize_path(query) == normalize_path(n.label)
            ):
                hits.append(n)
            if len(hits) >= limit:
                break
        return tuple(hits)

    def consumers_of(
        self, targets: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[ConsumerHit, ...]:
        keys = {(t.source_id, t.project_path, t.node_key) for t in targets}
        hits: list[ConsumerHit] = []
        for e in self.edges:
            if (e.to_source_id, e.to_project_path, e.to_key) not in keys:
                continue
            # A hop is served only when both ends are visible (FR-REL-06).
            if not (self._visible(e.source_id, caller) and self._visible(e.to_source_id, caller)):
                continue
            consumer = next(
                (
                    n for n in self.nodes
                    if (n.source_id, n.project_path, n.node_key)
                    == (e.source_id, e.project_path, e.from_key)
                ),
                None,
            )
            if consumer is None:
                continue
            hits.append(
                ConsumerHit(
                    consumer=consumer, relation=e.relation,
                    confidence=e.confidence, evidence=e.evidence,
                )
            )
            if len(hits) >= limit:
                break
        return tuple(hits)

    def successors_of(
        self, targets: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[ConsumerHit, ...]:
        keys = {(t.source_id, t.project_path, t.node_key) for t in targets}
        hits: list[ConsumerHit] = []
        for e in self.edges:
            if (e.source_id, e.project_path, e.from_key) not in keys:
                continue
            if not (self._visible(e.source_id, caller) and self._visible(e.to_source_id, caller)):
                continue
            successor = next(
                (
                    n for n in self.nodes
                    if (n.source_id, n.project_path, n.node_key)
                    == (e.to_source_id, e.to_project_path, e.to_key)
                ),
                None,
            )
            if successor is None:
                continue
            hits.append(
                ConsumerHit(
                    consumer=successor, relation=e.relation,
                    confidence=e.confidence, evidence=e.evidence,
                )
            )
            if len(hits) >= limit:
                break
        return tuple(hits)

    # -- the fact layer ------------------------------------------------------

    def project_graph(self, source_id: str, *, limit: int) -> ProjectGraph:
        nodes = [n for n in self.nodes if n.source_id == source_id][:limit]
        edges = [e for e in self.edges if e.source_id == source_id][:limit]
        return ProjectGraph(nodes=tuple(nodes), edges=tuple(edges))

    def source_has_facts(self, source_id: str) -> bool:
        return any(source_id in fact.repos for fact in self.facts.values())

    def upsert_facts(self, facts) -> FactWriteReport:  # noqa: ANN001 - port shape
        cleared = 0
        for fact in facts:
            key = fact.key
            previous = self.facts.get(key)
            self.facts[key] = fact
            if previous is not None and previous.evidence_at != fact.evidence_at:
                # The evidence moved: a decision judged the old version stops
                # applying and is cleared here, eagerly (FR-FCT-04).
                decision = self.decisions.get(("fact", key))
                if decision is not None and decision.evidence_at != fact.evidence_at:
                    del self.decisions[("fact", key)]
                    cleared += 1
        return FactWriteReport(stored=len(facts), decisions_cleared=cleared)

    def get_fact(self, key: str) -> FactDraft | None:
        return self.facts.get(key)

    def store_decision(self, decision: Decision) -> None:
        self.decisions[(decision.item_kind, decision.item_key)] = decision

    def _applies(self, fact: FactDraft) -> Decision | None:
        """The decision on a fact, when one exists and still applies: pending
        is the absence of one (FR-COR-04), and a decision whose evidence
        version moved reads as none."""
        decision = self.decisions.get(("fact", fact.key))
        if decision is None or decision.evidence_at != fact.evidence_at:
            return None
        return decision

    def review_facts(
        self, *, caller: Caller, limit: int
    ) -> tuple[ReviewRow, ...]:
        rows: list[ReviewRow] = []
        for fact in self.facts.values():
            if fact.grade is not ContractGrade.INFERRED:
                continue  # explicit-grade facts never wait (FR-FCT-02)
            if not all(self._visible(repo, caller) for repo in fact.repos):
                continue
            rows.append(ReviewRow(fact=fact, decision=self._applies(fact)))
            if len(rows) >= limit:
                break
        return tuple(rows)

    def live_facts_for(
        self, nodes: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[FactDraft, ...]:
        names = {n.node_key for n in nodes} | {n.label for n in nodes}
        live: list[FactDraft] = []
        for fact in self.facts.values():
            if fact.subject not in names and fact.object not in names:
                continue
            if not all(self._visible(repo, caller) for repo in fact.repos):
                continue
            decision = self._applies(fact)
            if decision is not None:
                if decision.action is DecisionAction.REJECT:
                    continue  # excluded from answers, row intact (FR-COR-04)
            elif fact.grade is not ContractGrade.EXPLICIT:
                continue  # unjudged and inferred: still waiting (FR-FCT-02)
            live.append(fact)
            if len(live) >= limit:
                break
        return tuple(live)


class FakeFactPipeline:
    """The fact inference pipeline as a fake (spec 010, US3): drafts handed
    back as stated, calls recorded, failure as an exception the use case must
    turn into a report. What a real pipeline does with a model stops here."""

    def __init__(self, drafts=(), error: Exception | None = None) -> None:
        self._drafts = tuple(drafts)
        self._error = error
        #: (source_id, allowed kinds, instructions), in call order.
        self.calls: list[tuple[str, tuple[str, ...], str | None]] = []

    def infer(self, context, *, instructions: str | None = None):
        self.calls.append((context.source_id, tuple(context.kinds), instructions))
        if self._error is not None:
            raise self._error
        return self._drafts
