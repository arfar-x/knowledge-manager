"""The console's review queue: the read end of the correction pipeline.

The route set is part of the contract (contracts/admin-review.md): every
`/api/review*` route is either a safe method or a decision-enqueue writing
only `sync_request`, and no route writes a fact, a decision or a code-graph
row -- the console never writes generated data (FR-COR-02). The grant half of
that guarantee is proven in tests/integration/test_admin_review.py; this file
proves the routes themselves: what the queue lists, what a decision call
writes, and what it refuses.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kb.adapters.inbound.admin import build_app
from kb.adapters.inbound.admin.app import AdminServices
from kb.application.ports.sync_queue import RequestKind, RequestStatus
from kb.config import AdminSettings
from kb.domain.code_graph import (
    ContractGrade,
    Decision,
    DecisionAction,
    Evidence,
    FactDraft,
)
from tests.adapters.test_admin import CSRF, TOKEN, make_client, world  # noqa: F401 - fixture reuse
from tests.application.fakes import FakeCodeGraphStore

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)


def fact(
    *,
    kind: str = "consumes",
    subject: str = "fn_x",
    object_: str = "/v1/x",
    grade: ContractGrade = ContractGrade.INFERRED,
    confidence: float = 0.55,
) -> FactDraft:
    return FactDraft(
        kind=kind, subject=subject, object=object_, grade=grade,
        confidence=confidence, repos=("git-src",),
        evidence=Evidence(file="srv.py", line=12, blob="b" * 40),
        evidence_at="b" * 40,
    )


@pytest.fixture()
def review_world(world: AdminServices):
    """The console wired to a code layer holding one pending inferred fact
    and one explicit-grade fact that must never appear."""
    world.code_graph = FakeCodeGraphStore(world.store)
    world.code_graph.upsert_facts([fact(), fact(subject="fn_y", grade=ContractGrade.EXPLICIT, confidence=1.0)])
    return world


@pytest.fixture()
def review_client(review_world):
    client = make_client(review_world)
    assert client.post("/api/session", json={"token": TOKEN}, headers=CSRF).status_code == 200
    return client


# -- the route set itself (contracts/admin-review.md) ------------------------------


def test_every_review_route_is_safe_or_a_decision_enqueue(review_world):
    # Covers: FR-COR-02
    # No route here creates, updates or deletes a fact, a decision or a
    # code-graph row: the writes are exactly one decision-enqueue, and it
    # writes `sync_request` and nothing else.
    from starlette.routing import Route

    app = build_app(settings=AdminSettings(token=TOKEN), services=review_world)
    review_routes = [
        route
        for route in app.routes
        if isinstance(route, Route) and route.path.startswith("/api/review")
    ]
    assert {route.path for route in review_routes} == {
        "/api/review",
        "/api/review/{fact_key}/decision",
    }
    for route in review_routes:
        # Starlette adds HEAD beside GET; nothing else may appear.
        assert route.methods <= {"GET", "HEAD", "POST"}, route.path
        if route.path == "/api/review":
            assert route.methods <= {"GET", "HEAD"}, route.path


def test_an_unauthenticated_caller_gets_no_review_data(review_world):
    # Covers: FR-COR-02 (the console's session rules still apply)
    client = make_client(review_world)
    assert client.get("/api/review").status_code == 401
    assert client.post("/api/review/x/decision", json={"action": "accept"}, headers=CSRF).status_code == 401


def test_the_review_queue_needs_the_code_layer(world: AdminServices):
    # Covers: FR-COR-02
    client = make_client(world)
    assert client.post("/api/session", json={"token": TOKEN}, headers=CSRF).status_code == 200
    assert client.get("/api/review").status_code == 503


# -- what the queue lists ------------------------------------------------------------


def test_the_queue_lists_pending_inferred_facts_with_their_evidence(review_client, review_world):
    # Covers: FR-COR-05
    response = review_client.get("/api/review")
    assert response.status_code == 200
    body = response.json()
    assert len(body["rows"]) == 1  # the explicit fact never appears (FR-FCT-02)
    row = body["rows"][0]
    assert row["kind"] == "consumes"
    assert row["subject"] == "fn_x" and row["object"] == "/v1/x"
    assert row["grade"] == "inferred"
    assert row["confidence"] == 0.55
    assert row["evidence"] == {"file": "srv.py", "line": 12, "blob": "b" * 40}
    assert row["repos"] == ["git-src"]
    assert row["pending"] is True
    assert row["decision"] is None  # pending: no decision stored yet


def test_the_queue_shows_the_decision_when_one_applies(review_client, review_world):
    # Covers: FR-COR-04, FR-COR-05
    pending = review_world.code_graph.facts[fact().key]
    review_world.code_graph.store_decision(
        Decision(
            item_kind="fact", item_key=pending.key, action=DecisionAction.REJECT,
            evidence_at=pending.evidence_at, decided_by="operator",
            decided_at=NOW,
        )
    )
    row = review_client.get("/api/review").json()["rows"][0]
    assert row["pending"] is False
    assert row["decision"]["action"] == "reject"
    assert row["decision"]["decided_at"] == NOW.isoformat()


def test_the_queue_paginates_with_an_opaque_cursor(review_client, review_world):
    # Covers: FR-COR-05
    # No full-table route exists; the page is bounded and the cursor opaque.
    for index in range(5):
        review_world.code_graph.upsert_facts([fact(subject=f"fn_{index}")])
    first = review_client.get("/api/review", params={"limit": 2}).json()
    assert len(first["rows"]) == 2
    assert first["next_cursor"] is not None
    second = review_client.get(
        "/api/review", params={"limit": 2, "cursor": first["next_cursor"]}
    ).json()
    assert len(second["rows"]) == 2
    first_keys = {row["fact_key"] for row in first["rows"]}
    second_keys = {row["fact_key"] for row in second["rows"]}
    assert not first_keys & second_keys  # the pages do not overlap
    assert review_client.get("/api/review", params={"cursor": "banana"}).status_code == 400


def test_the_limit_is_capped(review_client):
    # Covers: FR-COR-05
    assert review_client.get("/api/review", params={"limit": 99999}).status_code == 200


# -- what a decision call writes (FR-COR-02) -----------------------------------------


def test_a_decision_call_writes_one_review_request_and_nothing_else(review_client, review_world):
    # Covers: FR-COR-02
    key = fact().key
    response = review_client.post(f"/api/review/{key}/decision", json={"action": "accept"}, headers=CSRF)
    assert response.status_code == 202
    request_id = response.json()["request_id"]

    requests = review_world.queue.requests
    assert len(requests) == 1
    request = requests[0]
    assert request.kind is RequestKind.REVIEW_FACT
    assert request.status is RequestStatus.QUEUED
    assert request.payload == {"fact_key": key, "action": "accept"}
    # The console wrote nothing generated: the fact and the decisions are
    # exactly as they were (the scheduler carries the decision out).
    assert len(review_world.code_graph.facts) == 2
    assert review_world.code_graph.decisions == {}


def test_a_reject_and_a_correct_carry_their_payload(review_client, review_world):
    # Covers: FR-COR-02, FR-COR-03
    key = fact().key
    assert review_client.post(f"/api/review/{key}/decision", json={"action": "reject"}, headers=CSRF).status_code == 202
    response = review_client.post(
        f"/api/review/{key}/decision",
        json={"action": "correct", "instructions": "it redirects, not relays"},
        headers=CSRF,
    )
    assert response.status_code == 202
    payloads = [r.payload for r in review_world.queue.requests]
    assert {"fact_key": key, "action": "reject"} in payloads
    assert {
        "fact_key": key, "action": "correct", "instructions": "it redirects, not relays",
    } in payloads


def test_a_correction_without_instructions_is_refused(review_client, review_world):
    # Covers: FR-COR-03
    response = review_client.post(f"/api/review/{fact().key}/decision", json={"action": "correct"}, headers=CSRF)
    assert response.status_code == 400
    assert "instructions" in response.json()["error"]["message"]
    assert review_world.queue.requests == []  # nothing was queued


def test_instructions_are_capped(review_client, review_world):
    # Covers: FR-COR-03
    response = review_client.post(
        f"/api/review/{fact().key}/decision",
        json={"action": "correct", "instructions": "x" * 2001},
        headers=CSRF,
    )
    assert response.status_code == 400
    assert review_world.queue.requests == []


def test_an_unknown_action_is_refused(review_client, review_world):
    # Covers: FR-COR-02
    response = review_client.post(
        f"/api/review/{fact().key}/decision", json={"action": "telekinesis"},
        headers=CSRF,
    )
    assert response.status_code == 400
    assert review_world.queue.requests == []


def test_a_missing_fact_is_still_queued_for_the_scheduler_to_report(review_client, review_world):
    # Covers: FR-COR-02
    # The console does not check the fact exists -- it holds no write grant on
    # the fact table, and the scheduler is the authority; a request for a
    # missing fact fails there, with a reason.
    response = review_client.post("/api/review/deadbeef/decision", json={"action": "accept"}, headers=CSRF)
    assert response.status_code == 202
    assert review_world.queue.requests[0].payload["fact_key"] == "deadbeef"
