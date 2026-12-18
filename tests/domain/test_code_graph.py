"""The code layer's rules, proven where they live: an invalid draft must be
impossible to construct, the kind and relation floors must hold, evidence must
ride every row, and a fact's identity must survive every change but its claim.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from kb.domain.code_graph import (
    STRUCTURAL_KINDS,
    STRUCTURAL_RELATIONS,
    CodeEdge,
    CodeEdgeDraft,
    CodeMapDraft,
    CodeNode,
    CodeNodeDraft,
    Confidence,
    ContractGrade,
    Decision,
    DecisionAction,
    Evidence,
    FactDraft,
    UrlRef,
    fact_key,
    normalize_path,
)


def ev(file: str = "a.py", line: int = 1, blob: str = "b" * 40) -> Evidence:
    return Evidence(file=file, line=line, blob=blob)


def node(key: str = "n1", kind: str = "function", label: str = "x()") -> CodeNodeDraft:
    return CodeNodeDraft(node_key=key, kind=kind, label=label, evidence=ev())


# -- the floors (FR-CGR-02) ---------------------------------------------------


def test_the_structural_kinds_the_graph_must_hold_are_the_floor():
    # Covers: FR-CGR-02
    assert set(STRUCTURAL_KINDS) == {
        "endpoint", "job", "queue", "event", "topic",
        "producer", "consumer", "service",
    }
    # A draft holds any of them, and the symbol kinds beside them.
    for kind in (*STRUCTURAL_KINDS, "file", "function", "class", "module", "external"):
        assert node(kind=kind).kind == kind


def test_the_structural_relations_the_graph_must_hold_are_the_floor():
    # Covers: FR-CGR-02
    assert set(STRUCTURAL_RELATIONS) == {
        "call", "import", "emit", "subscribe", "route", "relay", "redirect",
        "transform",
    }
    # The extractor's own relations pass beside them: the floor is not a fence.
    edge = CodeEdgeDraft(
        relation="inherits", from_key="a", to_key="b",
        confidence=Confidence.EXTRACTED, evidence=ev(),
    )
    assert edge.relation == "inherits"


# -- an invalid draft is impossible to construct -------------------------------


@pytest.mark.parametrize("kind", ["two tokens", "x" * 65, " ", ""])
def test_a_node_kind_must_be_a_single_short_token(kind):
    with pytest.raises(ValidationError):
        node(kind=kind)


@pytest.mark.parametrize("relation", ["does not", "r" * 65, ""])
def test_an_edge_relation_must_be_a_single_short_token(relation):
    with pytest.raises(ValidationError):
        CodeEdgeDraft(
            relation=relation, from_key="a", to_key="b",
            confidence=Confidence.EXTRACTED, evidence=ev(),
        )


def test_an_edge_cannot_relate_a_node_to_itself():
    with pytest.raises(ValidationError, match="itself"):
        CodeEdgeDraft(
            relation="calls", from_key="a", to_key="a",
            confidence=Confidence.EXTRACTED, evidence=ev(),
        )


def test_an_edge_cannot_point_at_a_node_the_draft_does_not_hold():
    # A draft that crossed the boundary invalid is rejected at the boundary --
    # revalidation of the same shape, and direct construction alike.
    dumped = CodeMapDraft(commit="c1", nodes=(node("a"),)).model_dump()
    dumped["edges"] = [
        {
            "relation": "calls", "from_key": "a", "to_key": "ghost",
            "confidence": "extracted",
            "evidence": {"file": "a.py", "line": 1, "blob": "b" * 40},
        }
    ]
    with pytest.raises(ValidationError, match="does not hold"):
        CodeMapDraft.model_validate(dumped)
    with pytest.raises(ValidationError, match="does not hold"):
        CodeMapDraft(
            commit="c1",
            nodes=(node("a"),),
            edges=(
                CodeEdgeDraft(
                    relation="calls", from_key="a", to_key="ghost",
                    confidence=Confidence.EXTRACTED, evidence=ev(),
                ),
            ),
        )


def test_a_url_reference_cannot_be_attributed_to_a_missing_node():
    with pytest.raises(ValidationError, match="does not hold"):
        CodeMapDraft(
            commit="c1",
            nodes=(node("a"),),
            url_refs=(
                UrlRef(value="/v1/x", node_key="ghost", file="a.py", line=1, blob="b" * 40),
            ),
        )


def test_a_node_key_cannot_appear_twice():
    with pytest.raises(ValidationError, match="more than once"):
        CodeMapDraft(commit="c1", nodes=(node("a"), node("a")))


# -- evidence rides every row, and no row holds code text (FR-CGR-03) ---------


def test_a_node_without_evidence_cannot_be_constructed():
    with pytest.raises(ValidationError):
        CodeNodeDraft(node_key="a", kind="function", label="x()")


def test_an_edge_without_evidence_cannot_be_constructed():
    with pytest.raises(ValidationError):
        CodeEdgeDraft(
            relation="calls", from_key="a", to_key="b", confidence=Confidence.EXTRACTED
        )


def test_evidence_names_file_line_and_blob_identity_and_nothing_else():
    # Covers: FR-CGR-03
    e = Evidence(file="routes/api.php", line=42, blob="3e8d" * 10)
    assert (e.file, e.line, e.blob) == ("routes/api.php", 42, "3e8d" * 10)
    # The layer holds no code lines: a text field is not part of the shape.
    with pytest.raises(ValidationError):
        Evidence(file="a", line=1, blob="b" * 40, text="def x(): ...")
    # Line is the one field that may be unknown; file and blob may not.
    assert Evidence(file="a", line=None, blob="b" * 40).line is None
    with pytest.raises(ValidationError):
        Evidence(file="", line=1, blob="b" * 40)
    with pytest.raises(ValidationError):
        Evidence(file="a", line=1, blob="")
    with pytest.raises(ValidationError):
        Evidence(file="a", line=0, blob="b" * 40)


def test_a_stored_edge_names_both_ends_owners():
    # Covers: FR-CGR-03
    edge = CodeEdge(
        source_id="src", project_path="org/b", relation="call", from_key="f",
        to_source_id="src", to_project_path="org/a", to_key="endpoint:/x",
        confidence=Confidence.EXTRACTED, evidence=ev("b/client.ts", 7, "c" * 40),
    )
    assert (edge.source_id, edge.project_path) == ("src", "org/b")
    assert (edge.to_source_id, edge.to_project_path) == ("src", "org/a")


# -- fact identity and validation (FR-FCT-03, FR-COR-01) ----------------------


def test_the_fact_key_is_the_claim_and_never_its_evidence():
    # The storage half of FR-FCT-03 (re-sync updates, never duplicates) lands
    # with the fact pipeline in US3; what is proven here is the identity rule
    # it rests on.
    base = dict(
        kind="consumes", subject="org/repo-b", object="/v1/x/list",
        grade=ContractGrade.INFERRED, confidence=0.8, repos=("src",),
        evidence=ev(), evidence_at="c1",
    )
    key = fact_key("consumes", "org/repo-b", "/v1/x/list")
    assert FactDraft(**base).key == key
    # Re-inference at a moved commit, a new confidence, other repos: same key.
    moved = FactDraft(
        **{**base, "confidence": 0.95, "repos": ("other",), "evidence_at": "c2",
            "evidence": ev("other/file.ts", 3, "d" * 40)}
    )
    assert moved.key == key
    # A different claim is a different fact.
    assert fact_key("consumes", "org/repo-b", "/v1/y/list") != key
    assert fact_key("provides", "org/repo-b", "/v1/x/list") != key


@pytest.mark.parametrize(
    "bad",
    [
        dict(confidence=1.5),
        dict(confidence=-0.1),
        dict(repos=()),
        dict(kind="two tokens"),
        dict(evidence_at=""),
        dict(subject=""),
    ],
)
def test_an_invalid_fact_cannot_be_constructed(bad):
    base = dict(
        kind="consumes", subject="s", object="o", grade=ContractGrade.INFERRED,
        confidence=0.5, repos=("r",), evidence=ev(), evidence_at="c1",
    )
    with pytest.raises(ValidationError):
        FactDraft(**{**base, **bad})


def test_a_fact_cannot_name_the_same_repository_twice():
    with pytest.raises(ValidationError, match="more than once"):
        FactDraft(
            kind="consumes", subject="s", object="o", grade=ContractGrade.INFERRED,
            confidence=0.5, repos=("r", "r"), evidence=ev(), evidence_at="c1",
        )


def test_a_decision_names_its_item_and_the_evidence_it_judged():
    d = Decision(
        item_kind="fact", item_key="abc123", action=DecisionAction.REJECT,
        evidence_at="c1", decided_by="operator",
    )
    assert d.action is DecisionAction.REJECT
    assert d.correction is None
    # A correction carries its instruction; the other actions do not need one.
    correct = Decision(
        item_kind="fact", item_key="abc123", action=DecisionAction.CORRECT,
        correction="the relay is optional", evidence_at="c1", decided_by="operator",
    )
    assert correct.correction == "the relay is optional"
    with pytest.raises(ValidationError):
        Decision(item_kind="fact", item_key="k", action="accept", evidence_at="", decided_by="o")


# -- path normalization: the deterministic matching rule (plan P-2) ------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/v1/{id}/list", "/v1/*/list"),
        ("/v1/${id}/list", "/v1/*/list"),
        ("/v1/:id/list", "/v1/*/list"),
        ("/v1/<id>/list", "/v1/*/list"),
        ("/v1/x/list?query=1#frag", "/v1/x/list"),
        ("//v1///x//list//", "/v1/x/list"),
        ("/v1/42/list", "/v1/42/list"),
    ],
)
def test_normalize_path_collapses_parameters_and_noise(raw, expected):
    assert normalize_path(raw) == expected


def test_a_concrete_segment_never_matches_a_parameter_one():
    # The matching rule itself is claimed when the recovery pass lands (US2);
    # what is proven here is the normalization it rests on.
    assert normalize_path("/v1/42/list") != normalize_path("/v1/{id}/list")
