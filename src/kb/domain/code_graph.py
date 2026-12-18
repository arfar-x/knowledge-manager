"""The code layer's rules (specs/010-cross-repo-facts).

Pure models and pure functions: the extractor's validated draft, the stored
node and edge shapes, fact keys, path normalization for endpoint matching,
and the cross-repo matching itself. The same "an invalid value is impossible
to construct" rule the entry follows (FR-ENT-06), applied to code data: a
draft with an edge pointing at a node that does not exist cannot be stored.

The layer is derived, full stop: every value here is rebuilt from the code
maps at sync time, and nothing in here is hand-edited. The only human input
is a `Decision` -- a lens on generated data, which stops applying when the
evidence it judged moves.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from enum import Enum
from typing import Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: The structural node kinds the graph must be able to hold (FR-CGR-02). The
#: extractor's symbol kinds (file, function, class, module, external) ride
#: beside them -- the impact walks run over symbols too -- so the set is a
#: floor, not a ceiling.
STRUCTURAL_KINDS = (
    "endpoint", "job", "queue", "event", "topic",
    "producer", "consumer", "service",
)

#: The structural edge relations the graph must be able to hold (FR-CGR-02),
#: beside the extractor's own (call, imports, inherits, …): a floor, not a
#: ceiling -- any single-token relation passes the validators.
STRUCTURAL_RELATIONS = (
    "call", "import", "emit", "subscribe", "route", "relay", "redirect",
    "transform",
)

#: A segment that names a parameter rather than a resource: `{id}`, `${id}`,
#: `:id`, `<id>`. Two paths that differ only in parameter segments describe
#: the same contract surface, so matching collapses them to `*` (plan P-2).
_PARAM_SEGMENT = re.compile(r"^\{[^{}]*\}$|^\$\{[^{}]*\}$|^:[A-Za-z_][A-Za-z0-9_]*$|^<[^<>]*>$")


class Confidence(str, Enum):
    """The extractor's own tag on an edge, carried through unchanged: a
    deterministic finding, an inference, or a flagged doubt (FR-COR-05
    surfaces the doubtful ones)."""

    EXTRACTED = "extracted"
    INFERRED = "inferred"
    AMBIGUOUS = "ambiguous"


class ContractGrade(str, Enum):
    """What a fact was derived from (FR-FCT-02): an explicit contract
    artifact -- deterministic, live without review -- or code analysis, which
    carries its doubt into the review queue."""

    EXPLICIT = "explicit"
    INFERRED = "inferred"


class DecisionAction(str, Enum):
    ACCEPT = "accept"
    REJECT = "reject"
    CORRECT = "correct"


def _single_token(value: str, what: str) -> str:
    value = value.strip()
    if not value or any(char.isspace() for char in value) or len(value) > 64:
        raise ValueError(f"a {what} must be a single token of at most 64 characters")
    return value


class Evidence(BaseModel):
    """Where a row came from: the file, the line, and the blob identity of
    the version it was extracted from -- enough to fetch the real resource,
    never the code itself (FR-CGR-03)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str = Field(min_length=1)
    line: int | None = Field(default=None, ge=1)
    #: The git blob SHA of `file` at the extracted commit: pins the exact
    #: version a caller would fetch. Computed from the archive itself, so it
    #: costs no extra request.
    blob: str = Field(min_length=1)


class CodeNodeDraft(BaseModel):
    """One structural node as the extractor stated it. The key is the node's
    identity within its repository; the kind is a single token -- the
    structural kinds of FR-CGR-02 and the symbol kinds beside them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_key: str = Field(min_length=1)
    kind: str
    label: str = Field(min_length=1)
    evidence: Evidence

    @field_validator("kind")
    @classmethod
    def _kind_is_a_name(cls, value: str) -> str:
        return _single_token(value, "node kind")


class CodeEdgeDraft(BaseModel):
    """One within-repository relation as the extractor stated it: both ends
    are keys of nodes in the same draft, so an edge can never dangle, and
    every edge carries its evidence like every stored row must (FR-CGR-03)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relation: str
    from_key: str = Field(min_length=1)
    to_key: str = Field(min_length=1)
    confidence: Confidence
    evidence: Evidence

    @field_validator("relation")
    @classmethod
    def _relation_is_a_name(cls, value: str) -> str:
        return _single_token(value, "edge relation")

    @model_validator(mode="after")
    def _not_a_self_edge(self) -> "CodeEdgeDraft":
        if self.from_key == self.to_key:
            raise ValueError("an edge cannot relate a node to itself")
        return self


class UrlRef(BaseModel):
    """A path-like string literal at a call site, as the recovery pass
    recorded it -- attributed to the symbol node whose file and line contain
    it (plan P-2). Matched against every indexed repository's endpoints at
    build time; a match becomes a cross-repo `call` edge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str = Field(min_length=1)
    node_key: str = Field(min_length=1)
    file: str = Field(min_length=1)
    line: int | None = Field(default=None, ge=1)
    #: The blob of the file the literal was found in -- the call site's
    #: version identity, carried into the edge's evidence on a match.
    blob: str = Field(min_length=1)


class CodeMapDraft(BaseModel):
    """One repository's validated structural output at one commit: nodes,
    within-repo edges and the recorded url references. What `code_map`
    stores and what a rebuild reproduces the graph from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    commit: str = Field(min_length=1)
    nodes: tuple[CodeNodeDraft, ...] = ()
    edges: tuple[CodeEdgeDraft, ...] = ()
    url_refs: tuple[UrlRef, ...] = ()

    @model_validator(mode="after")
    def _edges_point_at_real_nodes(self) -> "CodeMapDraft":
        keys = set()
        for node in self.nodes:
            if node.node_key in keys:
                raise ValueError(f"node key {node.node_key!r} appears more than once")
            keys.add(node.node_key)
        for edge in self.edges:
            if edge.from_key not in keys or edge.to_key not in keys:
                raise ValueError(
                    f"edge {edge.relation!r} points at a node the draft does not hold"
                )
        for ref in self.url_refs:
            if ref.node_key not in keys:
                raise ValueError(
                    f"url reference {ref.value!r} is attributed to a node the draft does not hold"
                )
        return self


class CodeNode(BaseModel):
    """A stored code-graph row as served: the draft's fields plus where it
    lives. Identity is (source, project, node_key); the commit is part of
    every row's evidence (FR-CGR-03)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str = Field(min_length=1)
    project_path: str = Field(min_length=1)
    node_key: str = Field(min_length=1)
    kind: str
    label: str
    evidence: Evidence


class CodeEdge(BaseModel):
    """A stored code-graph edge as served: the row is owned by the calling
    repository -- `source_id` and `project_path` name its home -- and a
    cross-repo edge names both ends explicitly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str = Field(min_length=1)
    project_path: str = Field(min_length=1)
    relation: str
    from_key: str = Field(min_length=1)
    to_source_id: str = Field(min_length=1)
    to_project_path: str = Field(min_length=1)
    to_key: str = Field(min_length=1)
    confidence: Confidence
    evidence: Evidence


class RepoMap(BaseModel):
    """One repository's map as cross-repo matching sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str = Field(min_length=1)
    project_path: str = Field(min_length=1)
    draft: CodeMapDraft


def normalize_path(value: str) -> str:
    """A path as endpoint matching compares it: query and fragment dropped,
    parameter segments collapsed to `*`, leading and repeated slashes
    normalized. Both sides of every match go through here, so a call site's
    `/v1/${id}/list` reaches an endpoint declared `/v1/{id}/list` -- and a
    concrete segment never matches a parameter one: a missed edge, never a
    wrong one (plan P-2)."""
    path = value.split("?", 1)[0].split("#", 1)[0].strip()
    segments: list[str] = []
    for segment in path.split("/"):
        segment = segment.strip()
        if not segment:
            continue
        segments.append("*" if _PARAM_SEGMENT.match(segment) else segment)
    return "/" + "/".join(segments)


def cross_repo_edges(repos: Sequence[RepoMap]) -> tuple[CodeEdge, ...]:
    """The url references of every repository, matched against every
    indexed endpoint -- within and across repositories. Deterministic: a
    normalized-literal equality, no inference. One edge per claim, evidence
    from the call site (FR-CGR-04)."""
    endpoints: list[tuple[str, str, CodeNodeDraft]] = []
    for repo in repos:
        for node in repo.draft.nodes:
            if node.kind == "endpoint":
                endpoints.append((repo.source_id, repo.project_path, node))
    edges: dict[tuple, CodeEdge] = {}
    for repo in repos:
        for ref in repo.draft.url_refs:
            normalized = normalize_path(ref.value)
            if not normalized or normalized == "//":
                continue
            for source_id, project_path, node in endpoints:
                if normalize_path(node.label) != normalized:
                    continue
                claim = (
                    repo.source_id, repo.project_path, ref.node_key,
                    source_id, project_path, node.node_key, "call",
                )
                edges.setdefault(
                    claim,
                    CodeEdge(
                        source_id=repo.source_id,
                        project_path=repo.project_path,
                        relation="call",
                        from_key=ref.node_key,
                        to_source_id=source_id,
                        to_project_path=project_path,
                        to_key=node.node_key,
                        # A literal in code, matched deterministically: the
                        # extractor's own grade, not an inference.
                        confidence=Confidence.EXTRACTED,
                        evidence=Evidence(
                            file=ref.file, line=ref.line, blob=ref.blob
                        ),
                    ),
                )
    return tuple(edges.values())


def fact_key(kind: str, subject: str, object_: str) -> str:
    """The stable identity a fact -- and any decision on it -- attaches to:
    the claim itself, never its evidence, so re-extraction at a moved commit
    updates the same row instead of duplicating it (FR-FCT-03)."""
    payload = "\x00".join((kind, subject, object_))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class FactDraft(BaseModel):
    """One inferred claim as the pipeline stated it: a consumer, a provider,
    a served endpoint, a relay, a condition. Never a catalog entry, never a
    search result (FR-FCT-01); the relation kind comes from the
    console-managed vocabulary or it is rejected and counted (FR-FCT-05 --
    checked by the use case against the configured vocabulary)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    object: str = Field(min_length=1)
    grade: ContractGrade
    #: The pipeline's own doubt tag, 0..1. Doubtful facts wait in the review
    #: queue; explicit-grade facts stay live without it (FR-FCT-02).
    confidence: float = Field(ge=0.0, le=1.0)
    #: Every repository the fact names; it is visible exactly when all of
    #: them are.
    repos: tuple[str, ...] = Field(min_length=1)
    evidence: Evidence
    conditions: tuple[str, ...] = ()
    #: The evidence version this version of the fact was derived from.
    evidence_at: str = Field(min_length=1)

    @field_validator("kind")
    @classmethod
    def _kind_is_a_name(cls, value: str) -> str:
        return _single_token(value, "fact kind")

    @model_validator(mode="after")
    def _repos_are_usable(self) -> "FactDraft":
        for repo in self.repos:
            if not repo.strip():
                raise ValueError("a fact's repository list cannot hold an empty name")
        if len(set(self.repos)) != len(self.repos):
            raise ValueError("a fact names a repository more than once")
        return self

    @property
    def key(self) -> str:
        return fact_key(self.kind, self.subject, self.object)


class Decision(BaseModel):
    """A human accept/reject/correct stored beside generated data (FR-COR-
    01): it survives regeneration, is applied on read, and stops applying --
    then is cleared -- when the evidence it judged moves (FR-COR-04).
    `evidence_at` is the evidence version the decision was made against."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_kind: str = Field(min_length=1)
    item_key: str = Field(min_length=1)
    action: DecisionAction
    correction: str | None = None
    evidence_at: str = Field(min_length=1)
    decided_by: str = Field(min_length=1)
    #: Set when the decision was made; the store stamps it, so a decision
    #: built before storage may not carry it yet.
    decided_at: datetime | None = None