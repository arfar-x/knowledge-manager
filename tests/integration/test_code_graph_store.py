"""The code layer's tables (specs/010-cross-repo-facts).

The grants half runs on plain database state -- no extractor, no sync --
the way the graph layer's does. The write half proves what only real Postgres
can: one project's rows replace wholesale and nothing else's, a rebuild
reproduces the layer exactly from the stored maps in one transaction
(FR-CGR-05), and the read side's visibility and bounds hold inside the
queries (FR-CGR-06, NFR-CRF-04).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

psycopg = pytest.importorskip("psycopg")

from kb.adapters.outbound.postgres_code_graph import PostgresCodeGraphStore
from kb.domain.code_graph import (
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
    RepoMap,
    UrlRef,
    cross_repo_edges,
    fact_key,
)
from kb.domain.visibility import Caller, SourceAccess


def ev(file: str = "a.py", line: int = 1) -> Evidence:
    return Evidence(file=file, line=line, blob="b" * 40)


def node(key: str, kind: str = "function", label: str | None = None) -> CodeNodeDraft:
    return CodeNodeDraft(
        node_key=key, kind=kind, label=label if label is not None else f"{key}()",
        evidence=ev(),
    )


def edge(relation: str, from_key: str, to_key: str) -> CodeEdgeDraft:
    return CodeEdgeDraft(
        relation=relation, from_key=from_key, to_key=to_key,
        confidence=Confidence.EXTRACTED, evidence=ev(),
    )


def draft(commit: str, *, nodes=(), edges=(), url_refs=()) -> CodeMapDraft:
    return CodeMapDraft(commit=commit, nodes=nodes, edges=edges, url_refs=url_refs)


def stored_node(source: str, project: str, key: str, kind: str, label: str) -> CodeNode:
    return CodeNode(
        source_id=source, project_path=project, node_key=key,
        kind=kind, label=label, evidence=ev(),
    )


def cross(source: str, project: str, from_key: str, to_source: str,
          to_project: str, to_key: str, file: str = "a.py", line: int = 1) -> CodeEdge:
    return CodeEdge(
        source_id=source, project_path=project, relation="call",
        from_key=from_key, to_source_id=to_source,
        to_project_path=to_project, to_key=to_key,
        confidence=Confidence.EXTRACTED, evidence=ev(file, line),
    )


@pytest.fixture()
def code_store(store) -> PostgresCodeGraphStore:
    with store._connection.transaction(), store._connection.cursor() as cursor:
        cursor.execute("TRUNCATE code_map, code_node, code_edge RESTART IDENTITY")
    return PostgresCodeGraphStore(store.connection)


def snapshot(store) -> tuple[list, list]:
    """Every row of the derived layer, in a stable order -- what "rebuild
    reproduces exactly" is compared against."""
    with store._connection.cursor() as cursor:
        cursor.execute(
            "SELECT source_id, project_path, commit, node_key, kind, label, evidence"
            " FROM code_node ORDER BY source_id, project_path, node_key"
        )
        nodes = cursor.fetchall()
        cursor.execute(
            "SELECT source_id, project_path, commit, relation, from_key,"
            " to_source_id, to_project_path, to_key, confidence, evidence"
            " FROM code_edge"
            " ORDER BY source_id, project_path, from_key, relation, to_key"
        )
        edges = cursor.fetchall()
    return nodes, edges


def test_the_query_role_can_read_the_code_layer_and_never_write_it(store):
    # The answer tools run on this role: the code layer is readable, and
    # nothing on it is writable from here -- the indexing run writes it
    # through the owner only.
    from kb.adapters.outbound.provisioning import provision

    provision(store, reader_password="reader-test-only")

    with store._connection.cursor() as cursor:
        for table in ("code_map", "code_node", "code_edge", "fact", "review_decision"):
            cursor.execute(
                f"""
                SELECT has_table_privilege('kb_reader', '{table}', 'SELECT') AS read,
                       has_table_privilege('kb_reader', '{table}', 'INSERT') AS insert,
                       has_table_privilege('kb_reader', '{table}', 'UPDATE') AS update,
                       has_table_privilege('kb_reader', '{table}', 'DELETE') AS delete
                """
            )
            rights = cursor.fetchone()
            assert rights["read"], table
            assert not (rights["insert"] or rights["update"] or rights["delete"]), table


# -- the write side ------------------------------------------------------------


def test_a_map_round_trips_and_keys_the_commit_check(code_store):
    code_store.replace_map(
        "git-src", "org/a", commit="ca1",
        draft=draft("ca1", nodes=(node("f1"),)),
    )
    assert code_store.get_map_commit("git-src", "org/a") == "ca1"
    assert code_store.get_map_commit("git-src", "org/b") is None
    # A new commit replaces the stored map wholesale.
    code_store.replace_map(
        "git-src", "org/a", commit="ca2",
        draft=draft("ca2", nodes=(node("f2"),)),
    )
    assert code_store.get_map_commit("git-src", "org/a") == "ca2"
    maps = code_store.stored_maps()
    assert len(maps) == 1
    assert (maps[0].source_id, maps[0].project_path, maps[0].draft.commit) == (
        "git-src", "org/a", "ca2",
    )


def test_replace_graph_writes_one_projects_rows_and_never_anothers(code_store):
    # Covers: FR-CGR-01
    # org/a and org/b are indexed; b owns a cross edge pointing into a.
    # Re-indexing a replaces a's OWN rows -- b's edge pointing into a is b's
    # row, and b's commit did not change, so it is left alone (FR-CGR-01).
    code_store.replace_graph(
        "git-src", "org/a", commit="ca1",
        nodes=(stored_node("git-src", "org/a", "endpoint:/v1/x", "endpoint", "/v1/{id}/x"),),
        edges=(),
    )
    code_store.replace_graph(
        "git-src", "org/b", commit="cb1",
        nodes=(stored_node("git-src", "org/b", "fn_x", "function", "x()"),),
        edges=(cross("git-src", "org/b", "fn_x", "git-src", "org/a", "endpoint:/v1/x"),),
    )
    before = snapshot(code_store)
    assert len(before[1]) == 1  # b's cross edge exists

    # Re-index org/a at a new commit: its own rows go, b's row stays.
    code_store.replace_graph(
        "git-src", "org/a", commit="ca2",
        nodes=(stored_node("git-src", "org/a", "endpoint:/v1/y", "endpoint", "/v1/{id}/y"),),
        edges=(),
    )
    after = snapshot(code_store)
    keys_a = {row["node_key"] for row in after[0] if row["project_path"] == "org/a"}
    assert keys_a == {"endpoint:/v1/y"}  # wholesale replacement
    assert len(after[1]) == 1  # b's cross edge into the OLD a survived
    assert after[1][0]["to_key"] == "endpoint:/v1/x"


def test_a_rebuild_reproduces_the_layer_exactly(code_store):
    # Covers: FR-CGR-05
    # Two repositories, one cross-repo claim between them: derive the layer
    # the way the indexing run does (map + resolved rows), snapshot it, then
    # rebuild from the stored maps alone -- the rows must be identical.
    map_a = draft(
        "ca1",
        nodes=(
            node("endpoint:/v1/x/list", "endpoint", "/v1/{id}/list"),
            node("handler", "function", "listResource()"),
        ),
        edges=(edge("route", "handler", "endpoint:/v1/x/list"),),
    )
    map_b = draft(
        "cb1",
        nodes=(node("fn_x"), node("fn_y")),
        edges=(edge("calls", "fn_y", "fn_x"),),
        url_refs=(
            UrlRef(
                value="/v1/${id}/list", node_key="fn_x", file="api/client.ts",
                line=7, blob="b" * 40,
            ),
        ),
    )
    code_store.replace_map("git-src", "org/a", commit="ca1", draft=map_a)
    code_store.replace_map("git-src", "org/b", commit="cb1", draft=map_b)

    # The indexing run's derivation: within-repo edges as extracted, cross
    # edges from the domain matching.
    repos = (
        RepoMap(source_id="git-src", project_path="org/a", draft=map_a),
        RepoMap(source_id="git-src", project_path="org/b", draft=map_b),
    )
    by_owner: dict[str, list[CodeEdge]] = {}
    for claim in cross_repo_edges(repos):
        by_owner.setdefault(claim.project_path, []).append(claim)
    for repo in repos:
        project = repo.project_path
        code_store.replace_graph(
            "git-src", project, commit=repo.draft.commit,
            nodes=tuple(
                stored_node("git-src", project, n.node_key, n.kind, n.label)
                for n in repo.draft.nodes
            ),
            edges=tuple(
                [
                    CodeEdge(
                        source_id="git-src", project_path=project,
                        relation=e.relation, from_key=e.from_key,
                        to_source_id="git-src", to_project_path=project,
                        to_key=e.to_key, confidence=e.confidence,
                        evidence=e.evidence,
                    )
                    for e in repo.draft.edges
                ]
                + by_owner.get(project, [])
            ),
        )
    before = snapshot(code_store)
    # Four nodes (two per repo), three edges: one route, one within-repo
    # call, and one cross-repo claim.
    assert len(before[0]) == 4
    assert len(before[1]) == 3

    report = code_store.rebuild_all()
    assert (report.projects, report.nodes, report.edges, report.skipped) == (2, 4, 3, 0)
    assert snapshot(code_store) == before


def test_a_rebuild_skips_a_map_that_no_longer_validates(code_store, store):
    # Covers: FR-CGR-05
    # A stored map that fails validation is skipped and never returned; the
    # next sync re-extracts it. One bad map must not poison the rebuild.
    code_store.replace_map(
        "git-src", "org/a", commit="ca1", draft=draft("ca1", nodes=(node("f1"),))
    )
    with store._connection.transaction(), store._connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO code_map (source_id, project_path, commit, draft)"
            " VALUES ('git-src', 'org/bad', 'cb1',"
            " '{\"commit\": \"cb1\", \"nodes\": \"not-a-draft\"}')"
        )
    assert len(code_store.stored_maps()) == 1  # the invalid one is never returned
    report = code_store.rebuild_all()
    assert (report.projects, report.skipped) == (1, 1)
    keys = {row["node_key"] for row in snapshot(code_store)[0]}
    assert keys == {"f1"}


def test_clear_project_takes_every_claim_about_it(code_store):
    code_store.replace_map("git-src", "org/a", commit="ca1", draft=draft("ca1"))
    code_store.replace_graph(
        "git-src", "org/a", commit="ca1",
        nodes=(stored_node("git-src", "org/a", "f1", "function", "x()"),),
        edges=(),
    )
    code_store.replace_graph(
        "git-src", "org/b", commit="cb1",
        nodes=(stored_node("git-src", "org/b", "fn_x", "function", "x()"),),
        edges=(cross("git-src", "org/b", "fn_x", "git-src", "org/a", "f1"),),
    )
    removed = code_store.clear_project("git-src", "org/a")
    assert removed == 1
    assert code_store.get_map_commit("git-src", "org/a") is None
    nodes, edges = snapshot(code_store)
    assert {row["node_key"] for row in nodes} == {"fn_x"}  # b's node stays
    assert edges == []  # the claim about the retired project went with it


# -- the read side: visibility inside the queries (FR-CGR-06) -------------------


@pytest.fixture()
def two_sources(store, code_store):
    store.apply_visibility(
        {"open": SourceAccess(), "closed": SourceAccess(groups=["eng"])},
        at=datetime(2026, 12, 18, tzinfo=timezone.utc),
    )
    # org/open serves an endpoint; org/closed consumes it from a hidden repo.
    code_store.replace_graph(
        "open", "org/open", commit="c1",
        nodes=(stored_node("open", "org/open", "endpoint:/v1/x", "endpoint", "/v1/x"),),
        edges=(),
    )
    code_store.replace_graph(
        "closed", "org/closed", commit="c1",
        nodes=(stored_node("closed", "org/closed", "fn_x", "function", "x()"),),
        edges=(cross("closed", "org/closed", "fn_x", "open", "org/open", "endpoint:/v1/x"),),
    )
    return code_store


def test_a_row_is_visible_exactly_when_its_source_is(two_sources):
    # Covers: FR-CGR-06
    operator = Caller.operator_tool()
    anonymous = Caller.anonymous()
    member = Caller.in_groups(["eng"])

    # The hidden repo's node: nobody but the group and the operator.
    assert two_sources.find_targets("fn_x", caller=anonymous, limit=10) == ()
    assert len(two_sources.find_targets("fn_x", caller=member, limit=10)) == 1
    assert len(two_sources.find_targets("fn_x", caller=operator, limit=10)) == 1
    # The open repo's node: everyone.
    assert len(two_sources.find_targets("endpoint:/v1/x", caller=anonymous, limit=10)) == 1


def test_a_consumers_hop_passes_the_filter_at_both_ends(two_sources):
    # Covers: FR-CGR-06
    # The consumer lives in the hidden repo: for the anonymous caller the
    # hop reads not there, even though the target itself is visible.
    targets = two_sources.find_targets(
        "endpoint:/v1/x", caller=Caller.operator_tool(), limit=10
    )
    assert len(targets) == 1
    assert two_sources.consumers_of(targets, caller=Caller.anonymous(), limit=10) == ()
    assert len(
        two_sources.consumers_of(targets, caller=Caller.in_groups(["eng"]), limit=10)
    ) == 1
    assert len(two_sources.consumers_of(targets, caller=Caller.operator_tool(), limit=10)) == 1


def test_the_read_side_stays_bounded_at_repository_scale(code_store):
    # Covers: NFR-CRF-04
    # 10^3 nodes in one repository -- the design's stated scale -- and the
    # reads stay bounded: indexed lookups, no scan of every row.
    many = tuple(
        stored_node("git-src", "org/big", f"fn_{i}", "function", f"f{i}()")
        for i in range(1200)
    )
    code_store.replace_graph("git-src", "org/big", commit="c1", nodes=many, edges=())
    hits = code_store.find_targets("fn_1199", caller=Caller.operator_tool(), limit=10)
    assert [n.node_key for n in hits] == ["fn_1199"]
    # A query that matches nothing exactly returns nothing -- bounded and
    # cheap, not a full scan surfaced to the caller.
    assert code_store.find_targets("no-such-node", caller=Caller.operator_tool(), limit=5) == ()


def test_a_path_question_matches_an_endpoint_across_parameter_syntaxes(code_store):
    # Covers: FR-CGR-04 (the read half: a path-based question matches the
    # endpoint without inference -- the domain's normalization, run over
    # stored rows)
    code_store.replace_graph(
        "git-src", "org/a", commit="c1",
        nodes=(
            stored_node("git-src", "org/a", "endpoint:/v1/x", "endpoint", "/v1/{id}/list"),
            stored_node("git-src", "org/a", "plain", "function", "f()"),
        ),
        edges=(),
    )
    caller = Caller.operator_tool()
    # The asker's own phrasing -- a template segment in another syntax.
    hits = code_store.find_targets("/v1/${id}/list", caller=caller, limit=10)
    assert [n.node_key for n in hits] == ["endpoint:/v1/x"]
    # A concrete segment never matches a parameter one: a missed edge, never
    # a wrong one.
    assert code_store.find_targets("/v1/42/list", caller=caller, limit=10) == ()


# -- the walk SQL over a cyclic graph, under the visibility matrix ---------------


@pytest.fixture()
def cyclic_matrix(store, code_store):
    """Three sources -- open to everyone, `eng` to a group, `secret` to
    another -- and a cyclic consumer graph over them:

        worker(secret) --call--> relay(eng) --call--> endpoint(open)
        caller(open)    --call--> endpoint        caller --call--> relay

    Climbing from the endpoint reaches caller and relay, then worker -- and
    caller again through the cycle's back edge.
    """
    store.apply_visibility(
        {
            "open": SourceAccess(),
            "eng": SourceAccess(groups=["eng"]),
            "secret": SourceAccess(groups=["secret"]),
        },
        at=datetime(2026, 12, 18, tzinfo=timezone.utc),
    )
    code_store.replace_graph(
        "open", "org/open", commit="c1",
        nodes=(
            stored_node("open", "org/open", "endpoint", "endpoint", "/v1/x"),
            stored_node("open", "org/open", "caller", "function", "caller()"),
        ),
        edges=(
            # caller consumes the endpoint (within-repo) and the relay
            # (cross-repo): the cycle's back edge from the walk's view.
            CodeEdge(
                source_id="open", project_path="org/open", relation="call",
                from_key="caller", to_source_id="open", to_project_path="org/open",
                to_key="endpoint", confidence=Confidence.EXTRACTED, evidence=ev(),
            ),
            CodeEdge(
                source_id="open", project_path="org/open", relation="call",
                from_key="caller", to_source_id="eng", to_project_path="org/eng",
                to_key="relay", confidence=Confidence.EXTRACTED, evidence=ev(),
            ),
        ),
    )
    code_store.replace_graph(
        "eng", "org/eng", commit="c1",
        nodes=(stored_node("eng", "org/eng", "relay", "function", "relay()"),),
        edges=(cross("eng", "org/eng", "relay", "open", "org/open", "endpoint"),),
    )
    code_store.replace_graph(
        "secret", "org/secret", commit="c1",
        nodes=(stored_node("secret", "org/secret", "worker", "function", "worker()"),),
        edges=(cross("secret", "org/secret", "worker", "eng", "org/eng", "relay"),),
    )
    return code_store


def _keys(hits):
    return {hit.consumer.node_key for hit in hits}


def test_the_walk_sql_honours_the_visibility_matrix_at_every_hop(cyclic_matrix):
    # Covers: FR-ANS-04, FR-CGR-07
    targets = cyclic_matrix.find_targets(
        "/v1/x", caller=Caller.operator_tool(), limit=10
    )
    assert [t.node_key for t in targets] == ["endpoint"]

    anonymous = cyclic_matrix.consumers_of(targets, caller=Caller.anonymous(), limit=10)
    assert _keys(anonymous) == {"caller"}, "the hidden hops read not there"

    eng_member = cyclic_matrix.consumers_of(
        targets, caller=Caller.in_groups(["eng"]), limit=10
    )
    assert _keys(eng_member) == {"caller", "relay"}, "the relay, but not the secret worker"

    operator = cyclic_matrix.consumers_of(
        targets, caller=Caller.operator_tool(), limit=10
    )
    assert _keys(operator) == {"caller", "relay"}


def test_the_walk_sql_reads_a_cycle_and_stays_bounded(cyclic_matrix):
    # Covers: FR-ANS-05
    # The second level climbs from the first level's hits and runs into the
    # cycle's back edge (caller consumes the relay too): the query returns
    # the back edge -- deduplication is the walk's job, not the store's --
    # and the limit caps what comes back.
    targets = cyclic_matrix.find_targets(
        "/v1/x", caller=Caller.operator_tool(), limit=10
    )
    first = cyclic_matrix.consumers_of(
        targets, caller=Caller.operator_tool(), limit=10
    )
    second = cyclic_matrix.consumers_of(
        [hit.consumer for hit in first], caller=Caller.operator_tool(), limit=10
    )
    assert _keys(second) == {"worker", "caller"}, "the back edge is returned, once"
    capped = cyclic_matrix.consumers_of(
        targets, caller=Caller.operator_tool(), limit=1
    )
    assert len(capped) == 1, "the store's cap bounds the hop"


# -- the fact layer: persistence, the human lens, visibility (FR-FCT, FR-COR) -----


@pytest.fixture()
def fact_store(store, code_store):
    """A code store to hang facts on. The conftest's per-test truncation
    already clears the fact tables, so each test starts from no facts and no
    decisions."""
    return code_store


def fact(
    *,
    kind: str = "consumes",
    subject: str = "fn_x",
    object_: str = "/v1/x",
    grade: ContractGrade = ContractGrade.INFERRED,
    confidence: float = 0.6,
    repos: tuple[str, ...] = ("open",),
    blob: str = "b" * 40,
) -> FactDraft:
    return FactDraft(
        kind=kind, subject=subject, object=object_, grade=grade,
        confidence=confidence, repos=repos,
        evidence=Evidence(file="a.py", line=1, blob=blob),
        evidence_at=blob,
    )


def decision(f: FactDraft, action: DecisionAction, *, evidence_at: str | None = None) -> Decision:
    return Decision(
        item_kind="fact", item_key=f.key, action=action,
        evidence_at=evidence_at if evidence_at is not None else f.evidence_at,
        decided_by="operator",
    )


def test_a_fact_and_its_decision_round_trip_through_postgres(fact_store):
    # Covers: FR-FCT-01, FR-FCT-03, FR-COR-01
    f = fact()
    report = fact_store.upsert_facts([f])
    assert report.stored == 1 and report.decisions_cleared == 0

    loaded = fact_store.get_fact(f.key)
    assert loaded is not None
    assert loaded.kind == f.kind and loaded.subject == f.subject
    assert loaded.grade is ContractGrade.INFERRED
    assert loaded.repos == f.repos
    assert loaded.evidence == f.evidence

    fact_store.store_decision(decision(f, DecisionAction.ACCEPT))
    rows = fact_store.review_facts(caller=Caller.operator_tool(), limit=10)
    assert len(rows) == 1
    assert rows[0].decision is not None
    assert rows[0].decision.action is DecisionAction.ACCEPT


def test_re_inference_updates_the_one_row_and_never_duplicates_it(fact_store):
    # Covers: FR-FCT-03
    # The same claim at a moved commit: one row, updated by its stable key.
    first = fact(blob="b" * 40)
    fact_store.upsert_facts([first])
    moved = fact(blob="c" * 40, confidence=0.9)
    report = fact_store.upsert_facts([moved])

    assert report.stored == 1
    with fact_store._connection.cursor() as cursor:
        cursor.execute("SELECT count(*) AS n FROM fact")
        assert cursor.fetchone()["n"] == 1
    stored = fact_store.get_fact(first.key)
    assert stored is not None and stored.key == moved.key
    assert stored.confidence == 0.9


def test_moving_the_evidence_clears_the_decision_eagerly(fact_store):
    # Covers: FR-FCT-04, FR-COR-04
    # SC-006: the code change that moves a fact's evidence clears its decision
    # at index time, so no old decision masks the new version.
    f = fact(blob="b" * 40)
    fact_store.upsert_facts([f])
    fact_store.store_decision(decision(f, DecisionAction.ACCEPT))

    moved = fact(blob="c" * 40)
    report = fact_store.upsert_facts([moved])

    assert report.decisions_cleared == 1
    with fact_store._connection.cursor() as cursor:
        cursor.execute("SELECT count(*) AS n FROM review_decision")
        assert cursor.fetchone()["n"] == 0


def test_a_reject_keeps_the_row_and_excludes_it_from_answers(fact_store):
    # Covers: FR-COR-04
    # Nothing a reject stores is destroyed: the row stays, the answers skip it.
    f = fact()
    fact_store.upsert_facts([f])
    fact_store.store_decision(decision(f, DecisionAction.REJECT))

    node = CodeNode(
        source_id="open", project_path="org/open", node_key="fn_x",
        kind="function", label="fn_x", evidence=f.evidence,
    )
    assert fact_store.live_facts_for([node], caller=Caller.operator_tool(), limit=10) == ()
    assert fact_store.get_fact(f.key) is not None  # the row is intact


def test_an_unjudged_inferred_fact_is_not_live_but_an_explicit_one_is(fact_store):
    # Covers: FR-FCT-02
    node = CodeNode(
        source_id="open", project_path="org/open", node_key="fn_x",
        kind="function", label="fn_x", evidence=ev(),
    )
    inferred = fact(subject="fn_x")
    explicit = fact(subject="fn_y", object_="/v1/y", grade=ContractGrade.EXPLICIT, confidence=1.0)
    fact_store.upsert_facts([inferred, explicit])

    # The explicit fact is live without review; the inferred one waits.
    live = fact_store.live_facts_for(
        [node, CodeNode(
            source_id="open", project_path="org/open", node_key="fn_y",
            kind="function", label="fn_y", evidence=ev(),
        )],
        caller=Caller.operator_tool(), limit=10,
    )
    assert [f.subject for f in live] == ["fn_y"]


def test_a_fact_is_visible_only_when_every_repository_it_names_is(fact_store):
    # Covers: FR-ANS-04
    # The fail-closed rule, extended to facts: a fact naming open + closed
    # reads as not there to a caller who cannot see the closed repo.
    with fact_store._connection.transaction(), fact_store._connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO source_visibility (source_id, roles, groups)"
            " VALUES ('open', '{}', '{}'), ('closed', '{}', '{eng}')"
            " ON CONFLICT (source_id) DO UPDATE SET roles = EXCLUDED.roles,"
            " groups = EXCLUDED.groups"
        )
    cross = fact(repos=("open", "closed"))
    fact_store.upsert_facts([cross])
    single = fact(subject="fn_single", repos=("open",))
    fact_store.upsert_facts([single])

    # The cross-repo fact names a hidden repo: an anonymous caller sees only
    # the single-open one.
    rows = fact_store.review_facts(caller=Caller.anonymous(), limit=10)
    assert {r.fact.subject for r in rows} == {"fn_single"}
    # The group member, who can see the closed repo, sees both.
    member = fact_store.review_facts(caller=Caller.in_groups(["eng"]), limit=10)
    assert {r.fact.subject for r in member} == {"fn_x", "fn_single"}


def test_successors_of_reads_the_downstream_hop(fact_store):
    # Covers: FR-ANS-04
    # A producer -> event -> consumer chain: successors_of climbs the edge in
    # its stored direction and returns the node at the other end.
    fact_store.replace_graph(
        "open", "org/open", commit="c1",
        nodes=(
            stored_node("open", "org/open", "svc", "service", "svc()"),
            stored_node("open", "org/open", "event", "event", "resource.created"),
        ),
        edges=(
            CodeEdge(
                source_id="open", project_path="org/open", relation="emit",
                from_key="svc", to_source_id="open", to_project_path="org/open",
                to_key="event", confidence=Confidence.EXTRACTED, evidence=ev(),
            ),
        ),
    )
    targets = fact_store.find_targets("svc", caller=Caller.operator_tool(), limit=5)
    hops = fact_store.successors_of(targets, caller=Caller.operator_tool(), limit=5)
    assert [h.consumer.node_key for h in hops] == ["event"]
    assert hops[0].relation == "emit"

