"""Index the configured code repositories at sync time (specs/010-cross-repo-
facts).

One run over the repository list, keyed by the commit the sync just saw:

- **Unchanged commit, zero work.** A project whose head equals the stored
  map's commit is skipped before any fetch -- no extraction, no row rewrites
  (FR-CGR-01, SC-002). The head comes from the run's checkpoint when it has
  one; the gateway is the fallback for projects the checkpoint does not name
  (plan P-3).
- **New commit: fetch, extract, store.** The archive at that commit goes to
  the extractor, the validated map to `replace_map`, and the project's
  derived rows are rebuilt from it -- within-repo edges as extracted,
  cross-repo edges from the url references matched against every indexed
  repository's endpoints (plan P-2), resolved here at build time.
- **Every repository anchors itself.** One `system` entry per project,
  through the write funnel -- the only path that builds an entry
  (principle IV, FR-SYS-01). The entry is a pointer: the catalog keeps the
  path to the real resource, the code layer keeps the structure.

One repository's failure is recorded and skipped; the run finishes (XIV).
"""

from __future__ import annotations

import logging
from typing import Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from kb.application.ports.clock import Clock
from kb.application.ports.code_extractor import CodeExtractor
from kb.application.ports.code_gateway import CodeGateway
from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.ports.knowledge_source import SourceDocument
from kb.application.ports.summarizer import SummaryDraft
from kb.application.use_cases.reconcile_document import ReconcileDocument
from kb.domain.code_graph import CodeEdge, CodeMapDraft, CodeNode, cross_repo_edges
from kb.domain.content import ContentPolicy
from kb.domain.entry import EntryType, Location

logger = logging.getLogger(__name__)

#: Where the deterministic summary of a `system` entry travels, on the
#: document's `extra`. The funnel's summarizer for these entries returns
#: exactly what the document carries and never asks the model (the entry is a
#: pointer; there is nothing to summarize about a repository's location).
CARRIED_DRAFT_KEY = "carried_draft"


class IndexedProject(BaseModel):
    """One code repository the run indexes: what to fetch, where it lives,
    and the URL its catalog entry points at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str = Field(min_length=1)
    project_path: str = Field(min_length=1)
    #: The branch or tag to track; None is the repository's default branch.
    ref: str | None = None
    #: The canonical repository URL -- the `system` entry's location (FR-SYS-01).
    url: str = Field(min_length=1)
    #: What the system of record is, for the entry's location kind. The inner
    #: layers never name a source system (FR-SRC-06), so the composition root
    #: says it: the source config's own `kind` travels here.
    location_kind: str = Field(min_length=1)


class IndexReport(BaseModel):
    """What one indexing run did: the counts make "an unchanged sync costs
    nothing" checkable after the fact rather than claimed (NFR-CRF-02)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Repositories extracted and stored this run.
    indexed: int = 0
    #: Repositories left alone: unchanged commit (FR-CGR-01) or no commits.
    skipped: int = 0
    #: Per-repository failures, named with the reason -- recorded, never fatal.
    failed: tuple[str, ...] = ()
    #: `system` entries written through the funnel (FR-SYS-01).
    systems: int = 0


class IndexRepositories:
    """Ports only (NFR-CRF-03): the gateway fetches, the extractor maps, the
    store keeps, the funnel anchors. Which implementations those are stops at
    the composition root."""

    def __init__(
        self,
        gateway: CodeGateway,
        extractor: CodeExtractor,
        store: CodeGraphStore,
        reconcile: ReconcileDocument,
        clock: Clock,
    ) -> None:
        self._gateway = gateway
        self._extractor = extractor
        self._store = store
        self._reconcile = reconcile
        self._clock = clock

    def execute(
        self,
        projects: Sequence[IndexedProject],
        *,
        heads: Mapping[str, str] | None = None,
    ) -> IndexReport:
        """`heads` maps a project path to the head commit the sync run just
        saw -- the checkpoint, which is the head source when present
        (plan P-3). A project it does not name falls back to the gateway."""
        indexed = 0
        skipped = 0
        systems = 0
        failed: list[str] = []
        changed: list[tuple[IndexedProject, str, CodeMapDraft]] = []

        for project in projects:
            head: str | None = None
            try:
                head = (heads or {}).get(project.project_path)
                if not head:
                    head = self._gateway.head(project.project_path, ref=project.ref)
                # The anchor lands even when the extraction below fails: the
                # entry points at the real repository whether or not this run
                # could read its code (FR-SYS-01).
                self._anchor(project, head)
                systems += 1
                if head is None:
                    # A repository with no commits has nothing to extract.
                    skipped += 1
                    continue
                if self._store.get_map_commit(project.source_id, project.project_path) == head:
                    skipped += 1
                    continue
                archive = self._gateway.archive(project.project_path, ref=head)
                draft = self._extractor.extract(
                    archive, project=project.project_path, commit=head
                )
                if draft.commit != head:
                    # The extractor keys the draft by the commit it was handed
                    # (port contract); anything else would store a map the
                    # skip check can never match.
                    raise ValueError(
                        f"extractor keyed the draft at {draft.commit!r}, not {head!r}"
                    )
                self._store.replace_map(
                    project.source_id, project.project_path, commit=head, draft=draft
                )
                changed.append((project, head, draft))
                indexed += 1
            except Exception as exc:
                failed.append(
                    f"{project.project_path}: {str(exc).strip() or type(exc).__name__}"
                )
                logger.warning("indexing %s failed: %s", project.project_path, exc)

        self._build_graphs(changed, failed)
        return IndexReport(
            indexed=indexed,
            skipped=skipped,
            failed=tuple(failed),
            systems=systems,
        )

    # -- the pieces ----------------------------------------------------------

    def _anchor(self, project: IndexedProject, head: str | None) -> None:
        """The repository's one `system` entry, through the write funnel
        (FR-SYS-01): type `system`, external id the project path, located at
        the repository's canonical URL. The deterministic draft rides the
        document; the funnel's summarizer for these entries never asks the
        model."""
        last_segment = project.project_path.rsplit("/", 1)[-1]
        draft = SummaryDraft(
            title={"und": project.project_path},
            summary={"und": f"Code repository {project.project_path}."},
            keywords=(project.project_path, last_segment),
            aliases=(last_segment,),
        )
        document = SourceDocument(
            source_id=project.source_id,
            external_id=project.project_path,
            title=project.project_path,
            body="",
            location=Location(
                kind=project.location_kind,
                ref={"project": project.project_path},
                url=project.url,
            ),
            type=EntryType.SYSTEM,
            version=head,
            extra={CARRIED_DRAFT_KEY: draft.model_dump_json()},
        )
        self._reconcile.execute(document, content=ContentPolicy.off())

    def _build_graphs(
        self,
        changed: list[tuple[IndexedProject, str, CodeMapDraft]],
        failed: list[str],
    ) -> None:
        """The derived rows for the projects this run changed: within-repo
        edges as the extractor stated them, cross-repo edges from the url
        references matched against every indexed repository's endpoints
        (plan P-2). Only the changed projects' own rows are written -- an
        unchanged repository's rows are never rewritten (FR-CGR-01)."""
        if not changed:
            return
        try:
            repos = list(self._store.stored_maps())
            cross = cross_repo_edges(repos)
            by_owner: dict[tuple[str, str], list[CodeEdge]] = {}
            for edge in cross:
                by_owner.setdefault((edge.source_id, edge.project_path), []).append(edge)
            for project, head, draft in changed:
                nodes = tuple(
                    CodeNode(
                        source_id=project.source_id,
                        project_path=project.project_path,
                        node_key=node.node_key,
                        kind=node.kind,
                        label=node.label,
                        evidence=node.evidence,
                    )
                    for node in draft.nodes
                )
                within = tuple(
                    CodeEdge(
                        source_id=project.source_id,
                        project_path=project.project_path,
                        relation=edge.relation,
                        from_key=edge.from_key,
                        to_source_id=project.source_id,
                        to_project_path=project.project_path,
                        to_key=edge.to_key,
                        confidence=edge.confidence,
                        evidence=edge.evidence,
                    )
                    for edge in draft.edges
                )
                cross_edges = by_owner.get((project.source_id, project.project_path), ())
                self._store.replace_graph(
                    project.source_id,
                    project.project_path,
                    commit=head,
                    nodes=nodes,
                    edges=within + tuple(cross_edges),
                )
        except Exception as exc:
            failed.append(f"code graph: {str(exc).strip() or type(exc).__name__}")
            logger.exception("building the code graph failed")
