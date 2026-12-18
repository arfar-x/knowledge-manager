"""The impact walk: "what breaks if I change this?" (specs/010-cross-repo-facts, US2).

The structural half of the impact question, answered over the code graph
alone -- no model, no review loop (FR-ANS-01). The walk climbs from
the resolved target(s) outward through consumer edges, bounded twice over
(plan P-7): a depth cap and a result cap, module constants that the caller's
own arguments may only lower. Every hop carries the connecting edge's relation
and evidence, so an answer names where each consumption lives. Live facts'
conditions ride the walked nodes they attach to (FR-ANS-02).

Visibility holds at every hop: the store filters inside its queries, and an
invisible row reads not there, never denied (FR-ANS-04) -- which makes an
invisible target and a nonexistent one the same answer, by construction.

Grouping follows the catalog, not the graph: each project's hops are reported
under that project's `system` entry and its owning team, read straight from
the entry store (the team-attachment mechanism capability 009 settled on).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.ports.entry_store import EntryStore
from kb.domain.code_graph import CodeNode, Confidence, Evidence
from kb.domain.identity import entry_id_for
from kb.domain.visibility import Caller

#: The walk's bounds (plan P-7). The tool's `depth`/`limit` arguments may
#: only lower these, never raise them: a dense hub must not be able to turn
#: one question into an unbounded climb.
MAX_DEPTH = 5
MAX_RESULTS = 200

#: Fixed message, deliberately: the not-found payload must not vary with the
#: query, or an invisible target could be told apart from a nonexistent one.
_NOT_FOUND_MESSAGE = "no code node matches, or none the caller can see"


class ImpactHop(BaseModel):
    """One consumer found by the walk: the node, how far the climb reached
    it, and the edge that connects it -- relation, confidence and the
    call-site evidence (FR-CGR-07)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: CodeNode
    #: 1-based: the direct consumers of the target are level 1.
    level: int
    #: Level 1 is `direct`; beyond it, `transitive` (FR-ANS-01).
    direct: bool
    relation: str
    confidence: Confidence
    evidence: Evidence


class Condition(BaseModel):
    """A condition stored on a live fact, surfaced beside the walked node it
    attaches to (FR-ANS-02): the answer says where the condition lives, not
    just that one exists."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_key: str
    kind: str
    subject: str
    object: str
    conditions: tuple[str, ...]


class ProjectGroup(BaseModel):
    """One project's share of the answer, named by the catalog's own record
    of it: the `system` entry and the owning team, when the catalog holds
    one (FR-ANS-02)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    project_path: str
    system_entry_id: str
    owner_team: str | None
    hops: tuple[ImpactHop, ...]


class ImpactAnswers(BaseModel):
    """The answer shape of `kb_impact`: resolved targets, the bounded climb,
    the same hops grouped per project, and whether a cap stopped it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str  # "ok" | "not_found"
    targets: tuple[CodeNode, ...] = ()
    hops: tuple[ImpactHop, ...] = ()
    projects: tuple[ProjectGroup, ...] = ()
    #: True when the depth or result cap stopped the climb early (FR-ANS-05).
    truncated: bool = False
    depth_cap: int = MAX_DEPTH
    result_cap: int = MAX_RESULTS
    #: Conditions stored on live facts, beside the walked node each attaches
    #: to (FR-ANS-02). Empty while no fact carries one.
    conditions: tuple[Condition, ...] = ()

    def tool_payload(self) -> dict[str, Any]:
        """The `kb_impact` return shape (contracts/mcp-tools.md): the resolved
        targets, every hop with its connecting edge, the per-project grouping
        and the caps that applied. The not-found payload names nothing -- not
        the query, not what it might have matched."""
        if self.status == "not_found":
            return {"error": {"type": "not_found", "message": _NOT_FOUND_MESSAGE}}
        return {
            "status": "ok",
            "targets": [
                {
                    "node_key": t.node_key,
                    "kind": t.kind,
                    "label": t.label,
                    "project": {
                        "source_id": t.source_id,
                        "project_path": t.project_path,
                    },
                    "evidence": t.evidence.model_dump(),
                }
                for t in self.targets
            ],
            "hops": [
                {
                    "node_key": h.node.node_key,
                    "kind": h.node.kind,
                    "label": h.node.label,
                    "project": {
                        "source_id": h.node.source_id,
                        "project_path": h.node.project_path,
                    },
                    "relation": h.relation,
                    "confidence": h.confidence.value,
                    "level": h.level,
                    "direct": h.direct,
                    "evidence": h.evidence.model_dump(),
                }
                for h in self.hops
            ],
            "projects": [
                {
                    "source_id": g.source_id,
                    "project_path": g.project_path,
                    "system_entry_id": g.system_entry_id,
                    "owner_team": g.owner_team,
                    "node_keys": [h.node.node_key for h in g.hops],
                }
                for g in self.projects
            ],
            "truncated": self.truncated,
            "caps": {"depth": self.depth_cap, "results": self.result_cap},
            "conditions": [c.model_dump(mode="json") for c in self.conditions],
        }


class ImpactWalk:
    """The use case: ports only, a clock and a model nowhere (NFR-CRF-03)."""

    def __init__(self, store: CodeGraphStore, *, entries: EntryStore) -> None:
        self._store = store
        self._entries = entries

    def execute(
        self,
        target: str,
        *,
        caller: Caller,
        depth: int | None = None,
        limit: int | None = None,
    ) -> ImpactAnswers:
        depth_cap = MAX_DEPTH if depth is None else min(MAX_DEPTH, depth)
        result_cap = MAX_RESULTS if limit is None else min(MAX_RESULTS, limit)

        targets = self._store.find_targets(target, caller=caller, limit=result_cap)
        if not targets:
            # Invisible and nonexistent read the same, by construction: the
            # store already filtered, so nothing here can tell them apart.
            return ImpactAnswers(
                status="not_found", depth_cap=depth_cap, result_cap=result_cap
            )

        hops: list[ImpactHop] = []
        visited = {
            (t.source_id, t.project_path, t.node_key) for t in targets
        }
        frontier: list[CodeNode] = list(targets)
        level = 0
        while frontier and level < depth_cap and len(hops) < result_cap:
            level += 1
            hits = self._store.consumers_of(
                frontier, caller=caller, limit=result_cap - len(hops)
            )
            frontier = []
            for hit in hits:
                key = (
                    hit.consumer.source_id,
                    hit.consumer.project_path,
                    hit.consumer.node_key,
                )
                if key in visited:
                    continue  # the cycle's back edge: seen, not climbed twice
                visited.add(key)
                hops.append(
                    ImpactHop(
                        node=hit.consumer,
                        level=level,
                        direct=level == 1,
                        relation=hit.relation,
                        confidence=hit.confidence,
                        evidence=hit.evidence,
                    )
                )
                frontier.append(hit.consumer)

        # Stopped early with somewhere left to climb: the caps bounded it.
        truncated = bool(frontier) and (
            level >= depth_cap or len(hops) >= result_cap
        )

        groups: dict[tuple[str, str], list[ImpactHop]] = {}
        for hop in hops:
            groups.setdefault(
                (hop.node.source_id, hop.node.project_path), []
            ).append(hop)
        projects = tuple(
            ProjectGroup(
                source_id=source_id,
                project_path=project_path,
                system_entry_id=entry_id_for(source_id, project_path),
                owner_team=self._owner_team(source_id, project_path),
                hops=tuple(group),
            )
            for (source_id, project_path), group in groups.items()
        )

        return ImpactAnswers(
            status="ok",
            targets=targets,
            hops=tuple(hops),
            projects=projects,
            truncated=truncated,
            depth_cap=depth_cap,
            result_cap=result_cap,
            conditions=self._conditions(targets, hops, caller=caller, limit=result_cap),
        )

    def _conditions(
        self,
        targets: tuple[CodeNode, ...],
        hops: list[ImpactHop],
        *,
        caller: Caller,
        limit: int,
    ) -> tuple[Condition, ...]:
        """Live facts' conditions, surfaced beside the walked node each one
        names (FR-ANS-02). One bounded read for the whole answer; a fact
        with no conditions says nothing, so it is skipped."""
        walked: dict[str, CodeNode] = {}
        for node in [*targets, *(h.node for h in hops)]:
            walked[node.node_key] = node
            walked[node.label] = node
        facts = self._store.live_facts_for(
            [*targets, *(h.node for h in hops)], caller=caller, limit=limit
        )
        out: list[Condition] = []
        for fact in facts:
            if not fact.conditions:
                continue
            node = next(
                (walked[name] for name in (fact.subject, fact.object) if name in walked),
                None,
            )
            if node is None:
                continue
            out.append(
                Condition(
                    node_key=node.node_key,
                    kind=fact.kind,
                    subject=fact.subject,
                    object=fact.object,
                    conditions=fact.conditions,
                )
            )
        return tuple(out)

    def _owner_team(self, source_id: str, project_path: str) -> str | None:
        """The catalog's own record of who owns the project -- `Entry`'s
        team field, the mechanism capability 009 settled on. No entry, no
        team: absence is not an error."""
        entry = self._entries.get(entry_id_for(source_id, project_path))
        return entry.owner_team if entry is not None else None
