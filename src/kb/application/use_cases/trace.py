"""The event trace: "what happens when X?" (specs/010-cross-repo-facts, US4).

Flow and event-trace questions answered by deterministic assembly over
facts, code-graph edges and the catalog's own records -- no model call at
question time (FR-ANS-03). The walk is the impact walk's shape run the other
way when asked: downstream follows edges the way the flow goes
(`successors_of`), upstream climbs against it (`consumers_of`). Bounded twice
over with the same caps the impact walk uses (plan P-7), visibility held at
every hop -- a chain crossing a boundary stops there, and the invisible
remainder never appears (FR-ANS-04).

Each hop carries the connecting edge's relation and evidence, the owning
project's team from the catalog, and the live facts that name it -- a
condition stored on a fact rides the hop it attaches to.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from kb.application.ports.code_graph_store import CodeGraphStore
from kb.application.ports.entry_store import EntryStore
from kb.domain.code_graph import CodeNode, Confidence, Evidence, FactDraft
from kb.domain.identity import entry_id_for
from kb.domain.visibility import Caller

#: The trace's bounds, mirroring the impact walk's (plan P-7): the tool's
#: arguments may only lower them, never raise them.
MAX_DEPTH = 5
MAX_RESULTS = 200

DIRECTIONS = ("downstream", "upstream")

#: Fixed message, deliberately: the not-found payload must not vary with the
#: query, or an invisible start could be told apart from a nonexistent one.
_NOT_FOUND_MESSAGE = "no code node matches, or none the caller can see"


def _fact_payload(fact: FactDraft) -> dict[str, Any]:
    """The fact's claim and its conditions -- what an answer may rely on,
    without the evidence blob it was extracted from (the hop's own edge
    evidence is what points at the real code)."""
    return {
        "kind": fact.kind,
        "subject": fact.subject,
        "object": fact.object,
        "grade": fact.grade.value,
        "conditions": list(fact.conditions),
    }


class TraceHop(BaseModel):
    """One hop of the path: the node, how far the trace reached it, the edge
    that connects it, the owning project's team, and the live facts naming
    it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: CodeNode
    #: 1-based: what the start flows into directly is level 1.
    level: int
    relation: str
    confidence: Confidence
    evidence: Evidence
    owner_team: str | None
    facts: tuple[FactDraft, ...] = ()


class TraceAnswers(BaseModel):
    """The answer shape of `kb_trace`: the resolved start, the ordered path,
    and whether a cap stopped it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str  # "ok" | "not_found"
    direction: str = "downstream"
    start: CodeNode | None = None
    start_team: str | None = None
    start_facts: tuple[FactDraft, ...] = ()
    hops: tuple[TraceHop, ...] = ()
    #: True when the depth or result cap stopped the climb early (FR-ANS-05).
    truncated: bool = False
    depth_cap: int = MAX_DEPTH
    result_cap: int = MAX_RESULTS

    def tool_payload(self) -> dict[str, Any]:
        """The `kb_trace` return shape (contracts/mcp-tools.md). The
        not-found payload names nothing -- not the query, not what it might
        have matched."""
        if self.status == "not_found" or self.start is None:
            return {"error": {"type": "not_found", "message": _NOT_FOUND_MESSAGE}}
        return {
            "status": "ok",
            "direction": self.direction,
            "start": {
                "node_key": self.start.node_key,
                "kind": self.start.kind,
                "label": self.start.label,
                "project": {
                    "source_id": self.start.source_id,
                    "project_path": self.start.project_path,
                },
                "owner_team": self.start_team,
                "facts": [_fact_payload(f) for f in self.start_facts],
            },
            "hops": [
                {
                    "node_key": h.node.node_key,
                    "kind": h.node.kind,
                    "label": h.node.label,
                    "project": {
                        "source_id": h.node.source_id,
                        "project_path": h.node.project_path,
                    },
                    "owner_team": h.owner_team,
                    "relation": h.relation,
                    "confidence": h.confidence.value,
                    "level": h.level,
                    "evidence": h.evidence.model_dump(),
                    "facts": [_fact_payload(f) for f in h.facts],
                }
                for h in self.hops
            ],
            "truncated": self.truncated,
            "caps": {"depth": self.depth_cap, "results": self.result_cap},
        }


class TraceWalk:
    """The use case: ports only, a clock and a model nowhere (NFR-CRF-03)."""

    def __init__(self, store: CodeGraphStore, *, entries: EntryStore) -> None:
        self._store = store
        self._entries = entries
        self._teams: dict[tuple[str, str], str | None] = {}

    def execute(
        self,
        start: str,
        *,
        caller: Caller,
        direction: str = "downstream",
        limit: int | None = None,
    ) -> TraceAnswers:
        if direction not in DIRECTIONS:
            raise ValueError(
                f"direction must be one of {', '.join(DIRECTIONS)}, not {direction!r}"
            )
        result_cap = MAX_RESULTS if limit is None else min(MAX_RESULTS, limit)

        targets = self._store.find_targets(start, caller=caller, limit=result_cap)
        if not targets:
            # Invisible and nonexistent read the same, by construction: the
            # store already filtered, so nothing here can tell them apart.
            return TraceAnswers(
                status="not_found", direction=direction, result_cap=result_cap
            )

        step = (
            self._store.successors_of
            if direction == "downstream"
            else self._store.consumers_of
        )
        hops: list[TraceHop] = []
        visited = {
            (t.source_id, t.project_path, t.node_key) for t in targets
        }
        frontier: list[CodeNode] = list(targets)
        level = 0
        while frontier and level < MAX_DEPTH and len(hops) < result_cap:
            level += 1
            hits = step(frontier, caller=caller, limit=result_cap - len(hops))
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
                    TraceHop(
                        node=hit.consumer,
                        level=level,
                        relation=hit.relation,
                        confidence=hit.confidence,
                        evidence=hit.evidence,
                        owner_team=self._owner_team(
                            hit.consumer.source_id, hit.consumer.project_path
                        ),
                    )
                )
                frontier.append(hit.consumer)

        # Stopped early with somewhere left to climb: the caps bounded it.
        truncated = bool(frontier) and (
            level >= MAX_DEPTH or len(hops) >= result_cap
        )

        # Live facts ride the start and the hops they name -- one bounded
        # read for the whole answer, distributed by the names it matches.
        start_node = targets[0]
        facts = self._store.live_facts_for(
            [start_node, *(h.node for h in hops)], caller=caller, limit=result_cap
        )
        hops = tuple(
            hop.model_copy(update={"facts": _facts_naming(facts, hop.node)})
            for hop in hops
        )

        return TraceAnswers(
            status="ok",
            direction=direction,
            start=start_node,
            start_team=self._owner_team(start_node.source_id, start_node.project_path),
            start_facts=_facts_naming(facts, start_node),
            hops=hops,
            truncated=truncated,
            depth_cap=MAX_DEPTH,
            result_cap=result_cap,
        )

    def _owner_team(self, source_id: str, project_path: str) -> str | None:
        """The catalog's own record of who owns the project -- `Entry`'s
        team field, the mechanism capability 009 settled on. No entry, no
        team: absence is not an error."""
        key = (source_id, project_path)
        if key not in self._teams:
            entry = self._entries.get(entry_id_for(source_id, project_path))
            self._teams[key] = entry.owner_team if entry is not None else None
        return self._teams[key]


def _facts_naming(facts: tuple[FactDraft, ...], node: CodeNode) -> tuple[FactDraft, ...]:
    names = {node.node_key, node.label}
    return tuple(
        fact for fact in facts
        if fact.subject in names or fact.object in names
    )
