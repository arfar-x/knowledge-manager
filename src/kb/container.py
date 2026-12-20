"""The composition root: the one place adapters are constructed.

Everywhere else takes its dependencies as arguments, which is what lets the use
cases be tested with fakes and the adapters be swapped without touching
behavior. If you find yourself importing an adapter anywhere but here, that is
the design telling you something is in the wrong layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from kb.application.ports.clock import SystemClock
from kb.application.ports.summarizer import SummaryDraft
from kb.application.use_cases.entity_hub import EntityHub
from kb.application.use_cases.get_entry import GetEntry
from kb.application.use_cases.impact import ImpactWalk
from kb.application.use_cases.trace import TraceWalk
from kb.application.use_cases.reconcile_document import ReconcileDocument
from kb.application.use_cases.related_context import RelatedContext
from kb.application.use_cases.search_catalog import SearchCatalog
from kb.application.use_cases.sync_source import SyncSource
from kb.config import Settings

if TYPE_CHECKING:  # the adapter is imported lazily, see below
    from kb.adapters.inbound.admin.sso import ConsoleSSO
    from kb.adapters.outbound.postgres_store import PostgresEntryStore
    from kb.config import AdminSettings
    from kb.domain.visibility import Caller


class NullSummarizer:
    """Used when no model endpoint is configured.

    Sync then still runs: documents are catalogued under their real titles and
    remain findable by title and location, just undescribed. Blocking instead
    would make the catalog hostage to an endpoint it only needs while writing.
    """

    def draft(self, document) -> SummaryDraft:  # noqa: ANN001 - port shape
        return SummaryDraft()


@dataclass(slots=True)
class Container:
    settings: Settings
    store: "PostgresEntryStore"
    search: SearchCatalog
    get_entry: GetEntry
    sync: SyncSource
    #: Shared by every mechanism, so the scheduler reconciles through the same
    #: funnel sync does rather than building a second one.
    reconcile: ReconcileDocument
    clock: SystemClock
    #: The derived graph layer: chunks and edges, written only by the funnel
    #: and read by the query doors (specs/009-knowledge-graph).
    graph: Any = None
    #: The graph's question doors: the entity hub and the relation context.
    entity_hub: Any = None
    related: Any = None
    #: Run history, the request queue and the scheduler's heartbeat: operational
    #: state beside the catalog (see adapters/outbound/postgres_runs.py).
    runs: Any = None
    queue: Any = None
    heartbeats: Any = None
    #: Manual records, the `form` source's documents (FR-SRC-07).
    forms: Any = None
    #: The code layer (specs/010-cross-repo-facts): written only by the
    #: indexing run after a sync, read by the question doors. None until
    #: wired; the scheduler's indexing hook uses it.
    code_graph: Any = None
    #: `kb_impact`: the bounded walk over the code layer, answering "what
    #: breaks if I change this?" from stored data alone.
    impact: Any = None
    #: `kb_trace`: the flow and event-trace answer over the same layer --
    #: deterministic assembly, no model at question time (FR-ANS-03).
    trace: Any = None
    #: The semantic pass (spec 010, US3): infers facts at sync time on the
    #: model endpoint. None when no endpoint is configured -- then the
    #: review queue simply stays empty and nothing degrades.
    fact_pipeline: Any = None
    #: Closes whatever else was opened for the above.
    _closers: list[Callable[[], None]] = field(default_factory=list)

    def close(self) -> None:
        for close in self._closers:
            try:
                close()
            except Exception:  # shutting down; nothing useful left to do with it
                pass
        self.store.close()


def build(settings: Settings | None = None) -> Container:
    """Wire everything up against a real database.

    `psycopg` is imported here rather than at module scope so that importing
    `kb.container` -- which the CLI does to read `--help`, and tests do to check
    wiring -- doesn't require the driver to be installed.
    """
    from kb.adapters.outbound.postgres_connection import ResilientConnection
    from kb.adapters.outbound.postgres_code_graph import PostgresCodeGraphStore
    from kb.adapters.outbound.postgres_graph import PostgresGraphStore
    from kb.adapters.outbound.postgres_runs import (
        PostgresHeartbeat,
        PostgresRunLog,
        PostgresSyncQueue,
    )
    from kb.adapters.outbound.fixed_summarizer import CarriedDraftSummarizer
    from kb.adapters.outbound.form_source import PresetSummarizer
    from kb.adapters.outbound.postgres_forms import PostgresFormRecords
    from kb.adapters.outbound.postgres_store import PostgresEntryStore

    settings = settings or Settings.from_env()
    store = PostgresEntryStore.connect(settings.database_url)
    # The heartbeat is written from its own thread while a long sync holds the
    # main connection, so it gets a connection of its own rather than sharing
    # one across threads mid-transaction.
    beat_connection = ResilientConnection.to(settings.database_url)
    clock = SystemClock(settings.tzinfo)
    graph = PostgresGraphStore(store.connection)
    code_graph = PostgresCodeGraphStore(store.connection)
    # Manual records arrive with the wording their author approved; the model
    # is asked only for what does not (adapters/outbound/form_source.py).
    # The code layer's `system` entries carry a deterministic draft that the
    # model is never asked about (specs/010-cross-repo-facts); everything else
    # passes through untouched. Chunks are deterministic and need no model;
    # extraction is wired only when the endpoint is configured, and a source
    # extracts only when its vocabulary says so (container.build_extractor).
    reconcile = ReconcileDocument(
        store,
        CarriedDraftSummarizer(PresetSummarizer(build_summarizer(settings))),
        clock, graph=graph,
        extractor=build_extractor(settings),
    )
    return Container(
        settings=settings,
        store=store,
        search=SearchCatalog(
            store, clock, graph=graph,
            default_limit=settings.default_limit, stale_after=settings.stale_after
        ),
        get_entry=GetEntry(store, clock, stale_after=settings.stale_after),
        sync=SyncSource(store, reconcile, clock, graph=graph),
        reconcile=reconcile,
        clock=clock,
        graph=graph,
        entity_hub=EntityHub(store),
        related=RelatedContext(store, graph),
        runs=PostgresRunLog(store.connection),
        queue=PostgresSyncQueue(store.connection),
        heartbeats=PostgresHeartbeat(beat_connection),
        forms=PostgresFormRecords(store.connection),
        code_graph=code_graph,
        impact=ImpactWalk(code_graph, entries=store),
        trace=TraceWalk(code_graph, entries=store),
        fact_pipeline=build_fact_pipeline(settings),
        _closers=[beat_connection.close],
    )


def build_summarizer(settings: Settings):
    """The model endpoint, or a stand-in that describes nothing."""
    if not settings.summarizer_configured:
        return NullSummarizer()
    from kb.adapters.outbound.llm_summarizer import LlmSummarizer

    return LlmSummarizer(
        base_url=settings.summarizer_url,
        model=settings.summarizer_model,
        api_key=settings.summarizer_api_key,
        languages=settings.summary_languages,
        timeout=settings.summarizer_timeout,
    )


def build_extractor(settings: Settings):
    """The relation extractor on the same endpoint, or None when there is
    none: chunks stay deterministic, and a source extracts only when its
    vocabulary says so (spec 009, FR-REL-02)."""
    if not settings.summarizer_configured:
        return None
    from kb.adapters.outbound.llm_summarizer import LlmRelationExtractor

    return LlmRelationExtractor(
        base_url=settings.summarizer_url,
        model=settings.summarizer_model,
        api_key=settings.summarizer_api_key,
        timeout=settings.summarizer_timeout,
    )


def build_fact_pipeline(settings: Settings):
    """The fact inference pipeline on the same endpoint, or None when there
    is none: then the semantic pass is skipped and the review queue stays
    empty -- nothing else degrades (spec 010, US3)."""
    if not settings.summarizer_configured:
        return None
    from kb.adapters.outbound.llm_summarizer import LlmFactPipeline

    return LlmFactPipeline(
        base_url=settings.summarizer_url,
        model=settings.summarizer_model,
        api_key=settings.summarizer_api_key,
        timeout=settings.summarizer_timeout,
    )


def build_mcp_auth(settings: Settings) -> tuple[Any, Callable[[], "Caller"]]:
    """The MCP front's authentication (FR-AUTH): provider + caller resolver.

    `(None, anonymous)` when no OIDC provider is configured. The provider's
    discovery round trip happens here, at startup, where a wrong OIDC_ISSUER
    fails with the variable named rather than on the first request.
    """
    from kb.adapters.outbound.oidc import build_auth

    return build_auth(settings)


def build_admin_sso(admin_settings: AdminSettings) -> ConsoleSSO | None:
    """The console's SSO client, or None when it opens with the token (FR-AUTH-09).

    Built here because the composition root is the only place adapters are
    constructed: the authlib client is registered against the provider here,
    and the console receives it as a dependency, never builds it itself.
    """
    from kb.adapters.inbound.admin.sso import build_sso

    if not admin_settings.sso_live:
        return None
    return build_sso(admin_settings)


@dataclass(slots=True)
class AdminContainer:
    """What the admin console is wired to: reads of everything, and the few
    tables it may write -- never the catalog (FR-ADM-04), which the database
    role enforces whatever this object is handed."""

    settings: Settings
    store: "PostgresEntryStore"
    runs: Any
    queue: Any
    heartbeats: Any
    clock: SystemClock
    #: Has `check()`; None when no summarizer is configured.
    summarizer: Any = None
    #: `EditSources`: how the console changes kb-sources.yaml.
    sources_editor: Any = None
    #: `ManageForms`, `DraftSummary` and the records themselves (FR-ADM-12/13).
    forms: Any = None
    manage_forms: Any = None
    draft_summary: Any = None
    #: What `kb_get` returns, without queueing a refresh: the console's role may
    #: not write the refresh queue.
    get_entry: Any = None
    #: The derived graph layer, read-only (specs/009-knowledge-graph), and
    #: `RelatedContext` over it for the console's relation panel.
    graph: Any = None
    related: Any = None
    #: `SearchCatalog` wired exactly as the model-facing door's (FR-ADM-24).
    search: Any = None
    #: `EntityHub`, `ImpactWalk` and `TraceWalk` -- the search page's copies of
    #: the other phrase-applicable tools (FR-ADM-24), wired as the
    #: model-facing door's and called with the operator's scope (FR-GRV-03).
    entity_hub: Any = None
    impact: Any = None
    trace: Any = None
    #: The code layer, read-only for the review queue (specs/010-cross-repo-
    #: facts): the console's role cannot write facts or decisions, and the
    #: review routes only read the queue and enqueue decisions (FR-COR-02).
    code_graph: Any = None
    #: Room for what later parts of the console add.
    extras: dict[str, Any] = field(default_factory=dict)

    def close(self) -> None:
        self.store.close()


def build_admin(settings: Settings | None = None) -> AdminContainer:
    """Wire the console against the database as `kb_admin`.

    One connection, used from one event-loop thread (see admin/app.py), so no
    pool and no cross-thread transactions.
    """
    from kb.adapters.outbound.postgres_runs import (
        PostgresHeartbeat,
        PostgresRunLog,
        PostgresSyncQueue,
    )
    from pathlib import Path

    from kb.adapters.outbound.postgres_sources import PostgresSourceHistory
    from kb.adapters.outbound.postgres_graph import PostgresGraphStore
    from kb.adapters.outbound.postgres_code_graph import PostgresCodeGraphStore
    from kb.adapters.outbound.postgres_store import PostgresEntryStore
    from kb.adapters.outbound.source_factory import BUILDABLE_KINDS, missing_credentials
    from kb.adapters.outbound.sources_editor import RuamelSourceEditor
    from kb.adapters.outbound.sources_file import FileSourcesFile
    from kb.adapters.outbound.postgres_forms import PostgresFormRecords
    from kb.application.use_cases.draft_summary import DraftSummary
    from kb.application.use_cases.edit_sources import EditSources
    from kb.application.use_cases.manage_forms import ManageForms
    from kb.application.use_cases.related_context import RelatedContext
    from kb.application.use_cases.request_sync import RequestSync
    from kb.application.use_cases.search_catalog import SearchCatalog

    settings = settings or Settings.from_env()
    store = PostgresEntryStore.connect(settings.database_url)
    heartbeats = PostgresHeartbeat(store.connection)
    clock = SystemClock(settings.tzinfo)
    queue = PostgresSyncQueue(store.connection)
    forms = PostgresFormRecords(store.connection)
    graph = PostgresGraphStore(store.connection)
    code_graph = PostgresCodeGraphStore(store.connection)
    summarizer = build_summarizer(settings) if settings.summarizer_configured else None

    def scheduler_credentials():
        beat = heartbeats.last_beat()
        return beat.credentials if beat else {}

    return AdminContainer(
        settings=settings,
        store=store,
        runs=PostgresRunLog(store.connection),
        queue=queue,
        heartbeats=heartbeats,
        clock=clock,
        summarizer=summarizer,
        forms=forms,
        manage_forms=ManageForms(forms, RequestSync(queue, clock), clock),
        draft_summary=DraftSummary(summarizer) if summarizer is not None else None,
        get_entry=GetEntry(
            store, clock, stale_after=settings.stale_after, queue_refresh=False
        ),
        graph=graph,
        related=RelatedContext(store, graph),
        code_graph=code_graph,
        search=SearchCatalog(
            store, clock, graph=graph,
            default_limit=settings.default_limit, stale_after=settings.stale_after
        ),
        entity_hub=EntityHub(store),
        impact=ImpactWalk(code_graph, entries=store),
        trace=TraceWalk(code_graph, entries=store),
        sources_editor=EditSources(
            FileSourcesFile(Path(settings.sources_file)),
            RuamelSourceEditor(),
            PostgresSourceHistory(store.connection),
            clock,
            credentials=scheduler_credentials,
            buildable_kinds=BUILDABLE_KINDS,
            missing_credentials=missing_credentials,
        ),
    )
