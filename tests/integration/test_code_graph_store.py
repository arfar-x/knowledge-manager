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
    Evidence,
    RepoMap,
    UrlRef,
    cross_repo_edges,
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
