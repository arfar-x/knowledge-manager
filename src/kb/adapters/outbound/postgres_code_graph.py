"""`CodeGraphStore` backed by Postgres (specs/010-cross-repo-facts).

The write side is the indexing run's: `replace_map` stores the raw validated
map -- the rebuild source -- and `replace_graph` writes one project's derived
rows in a single transaction, so a reader sees the old layer or the new one,
never half (FR-CGR-05). `rebuild_all` is the other way in: it re-derives the
whole layer from the stored maps alone, through the same domain matching the
indexing use case runs, so there is one derivation, never two.

The read side serves questions, bounded and visibility-filtered inside the
queries the way the graph store's are (FR-CGR-06, FR-ANS-04): the
`source_visibility` predicate repeats the caller's groups and roles per row,
and an invisible row reads as not there, never as denied.

One deliberate limit: endpoint path matching normalizes in Python (the rule
lives in the domain), so a path question scans the endpoint rows -- sparse by
nature, a few routes per repository -- while node-key and label matches ride
the indexes. A `label_norm` column would trade a schema field for that scan;
it is not worth it until endpoint counts say so.
"""

from __future__ import annotations

import json
from typing import Sequence

import psycopg
from psycopg.rows import dict_row
from pydantic import ValidationError

from kb.application.ports.code_graph_store import (
    CodeRebuildReport,
    ConsumerHit,
    FactWriteReport,
    ProjectGraph,
    ReviewRow,
)
from kb.domain.code_graph import (
    CodeEdge,
    CodeMapDraft,
    CodeNode,
    Decision,
    Evidence,
    FactDraft,
    RepoMap,
    cross_repo_edges,
    normalize_path,
)
from kb.domain.visibility import Caller


def _visible_sql(alias: str) -> str:
    """The capability 005 predicate, repeated per row: a row is visible
    exactly when its repository's source is visible to the caller
    (FR-CGR-06). No source_visibility row = not visible (fail closed)."""
    return f"""(
    %(operator)s
    OR EXISTS (
        SELECT 1 FROM source_visibility v WHERE v.source_id = {alias}.source_id
          AND ((cardinality(v.roles) > 0 AND v.roles && %(roles)s::text[])
            OR (cardinality(v.roles) = 0
                AND (cardinality(v.groups) = 0 OR v.groups && %(groups)s::text[])))))
"""


def _caller_params(caller: Caller) -> dict[str, object]:
    return {
        "operator": caller.operator,
        "roles": sorted(caller.roles),
        "groups": sorted(caller.groups),
    }


def _evidence_json(evidence: Evidence) -> str:
    return json.dumps(evidence.model_dump())


#: The fail-closed rule for facts (FR-ANS-04): a fact is visible exactly when
#: every repository it names is. One invisible repo hides the whole fact --
#: a source with no visibility row is visible to nobody, so the `NOT EXISTS`
#: over the unnested repos fails closed.
def _all_repos_visible_sql(repos_expr: str) -> str:
    return f"""NOT EXISTS (
    SELECT 1 FROM unnest({repos_expr}) AS rv(repo)
     WHERE NOT (
        %(operator)s
        OR EXISTS (
            SELECT 1 FROM source_visibility v WHERE v.source_id = rv.repo
              AND ((cardinality(v.roles) > 0 AND v.roles && %(roles)s::text[])
                OR (cardinality(v.roles) = 0
                    AND (cardinality(v.groups) = 0 OR v.groups && %(groups)s::text[])))))
)"""


#: The fact columns, in the order `_row_to_fact` reads them.
_FACT_COLUMNS = (
    "fact_key, kind, subject, object, grade, confidence, repos, evidence,"
    " conditions, evidence_at"
)


def _row_to_fact(row: dict) -> FactDraft:
    return FactDraft(
        kind=row["kind"],
        subject=row["subject"],
        object=row["object"],
        grade=row["grade"],
        confidence=row["confidence"],
        repos=tuple(row["repos"]),
        evidence=Evidence.model_validate(row["evidence"]),
        conditions=tuple(row["conditions"]),
        evidence_at=row["evidence_at"],
    )


class PostgresCodeGraphStore:
    """Implements `kb.application.ports.CodeGraphStore`."""

    def __init__(self, connection: psycopg.Connection) -> None:
        self._connection = connection
        self._connection.row_factory = dict_row

    # -- write side: the indexing run only ----------------------------------

    def replace_map(
        self, source_id: str, project_path: str, *, commit: str, draft: CodeMapDraft
    ) -> None:
        with self._connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO code_map (source_id, project_path, commit, draft)
                VALUES (%s, %s, %s, %s::jsonb)
                ON CONFLICT (source_id, project_path) DO UPDATE
                   SET commit = EXCLUDED.commit,
                       draft = EXCLUDED.draft,
                       extracted_at = now()
                """,
                (source_id, project_path, commit, draft.model_dump_json()),
            )

    def get_map_commit(self, source_id: str, project_path: str) -> str | None:
        with self._connection.cursor() as cursor:
            cursor.execute(
                "SELECT commit FROM code_map WHERE source_id = %s AND project_path = %s",
                (source_id, project_path),
            )
            row = cursor.fetchone()
        return row["commit"] if row else None

    def stored_maps(self) -> tuple[RepoMap, ...]:
        maps: list[RepoMap] = []
        with self._connection.cursor() as cursor:
            cursor.execute(
                "SELECT source_id, project_path, draft FROM code_map"
                " ORDER BY source_id, project_path"
            )
            for row in cursor.fetchall():
                try:
                    draft = CodeMapDraft.model_validate(row["draft"])
                except ValidationError:
                    # A map that no longer validates is skipped and never
                    # returned; the next sync re-extracts it (FR-CGR-05).
                    continue
                maps.append(
                    RepoMap(
                        source_id=row["source_id"],
                        project_path=row["project_path"],
                        draft=draft,
                    )
                )
        return tuple(maps)

    def replace_graph(
        self,
        source_id: str,
        project_path: str,
        *,
        commit: str,
        nodes: Sequence[CodeNode],
        edges: Sequence[CodeEdge],
    ) -> None:
        # One transaction: the old rows or the new ones, never half (FR-CGR-05).
        # Only this project's OWN rows go -- a cross edge pointing into it
        # belongs to the calling repository, whose commit did not change, so
        # its rows are not rewritten (FR-CGR-01).
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM code_node WHERE source_id = %s AND project_path = %s",
                (source_id, project_path),
            )
            cursor.execute(
                "DELETE FROM code_edge WHERE source_id = %s AND project_path = %s",
                (source_id, project_path),
            )
            cursor.executemany(
                """
                INSERT INTO code_node
                    (source_id, project_path, commit, node_key, kind, label, evidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT DO NOTHING
                """,
                [
                    (
                        node.source_id, node.project_path, commit, node.node_key,
                        node.kind, node.label, _evidence_json(node.evidence),
                    )
                    for node in nodes
                ],
            )
            cursor.executemany(
                """
                INSERT INTO code_edge
                    (source_id, project_path, commit, relation, from_key,
                     to_source_id, to_project_path, to_key, confidence, evidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT DO NOTHING
                """,
                [
                    (
                        edge.source_id, edge.project_path, commit, edge.relation,
                        edge.from_key, edge.to_source_id, edge.to_project_path,
                        edge.to_key, edge.confidence.value, _evidence_json(edge.evidence),
                    )
                    for edge in edges
                ],
            )

    def clear_project(self, source_id: str, project_path: str) -> int:
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM code_map WHERE source_id = %s AND project_path = %s",
                (source_id, project_path),
            )
            cursor.execute(
                "SELECT count(*) AS n FROM code_node"
                " WHERE source_id = %s AND project_path = %s",
                (source_id, project_path),
            )
            removed = cursor.fetchone()["n"]
            cursor.execute(
                "DELETE FROM code_node WHERE source_id = %s AND project_path = %s",
                (source_id, project_path),
            )
            # A retired project takes every claim about it with it, from
            # whichever repository owns the row.
            cursor.execute(
                """
                DELETE FROM code_edge
                 WHERE (source_id = %s AND project_path = %s)
                    OR (to_source_id = %s AND to_project_path = %s)
                """,
                (source_id, project_path, source_id, project_path),
            )
        return removed

    def rebuild_all(self) -> CodeRebuildReport:
        """Re-derive the whole layer from the stored maps, in one transaction
        (FR-CGR-05): within-repo edges from each draft, cross-repo edges from
        url references matched against every indexed endpoint -- the same
        domain matching the indexing run uses, so a rebuild reproduces the
        layer exactly."""
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                "SELECT source_id, project_path, draft FROM code_map"
                " ORDER BY source_id, project_path"
            )
            repos: list[RepoMap] = []
            skipped = 0
            for row in cursor.fetchall():
                try:
                    draft = CodeMapDraft.model_validate(row["draft"])
                except ValidationError:
                    skipped += 1
                    continue
                repos.append(
                    RepoMap(
                        source_id=row["source_id"],
                        project_path=row["project_path"],
                        draft=draft,
                    )
                )
            nodes: list[tuple] = []
            edges: list[tuple] = []
            for repo in repos:
                for node in repo.draft.nodes:
                    nodes.append(
                        (
                            repo.source_id, repo.project_path, repo.draft.commit,
                            node.node_key, node.kind, node.label,
                            _evidence_json(node.evidence),
                        )
                    )
                for edge in repo.draft.edges:
                    edges.append(
                        (
                            repo.source_id, repo.project_path, repo.draft.commit,
                            edge.relation, edge.from_key,
                            repo.source_id, repo.project_path, edge.to_key,
                            edge.confidence.value, _evidence_json(edge.evidence),
                        )
                    )
            for edge in cross_repo_edges(repos):
                edges.append(
                    (
                        edge.source_id, edge.project_path,
                        self._map_commit_of(repos, edge.source_id, edge.project_path),
                        edge.relation, edge.from_key,
                        edge.to_source_id, edge.to_project_path, edge.to_key,
                        edge.confidence.value, _evidence_json(edge.evidence),
                    )
                )
            cursor.execute("DELETE FROM code_node")
            cursor.execute("DELETE FROM code_edge")
            cursor.executemany(
                """
                INSERT INTO code_node
                    (source_id, project_path, commit, node_key, kind, label, evidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT DO NOTHING
                """,
                nodes,
            )
            cursor.executemany(
                """
                INSERT INTO code_edge
                    (source_id, project_path, commit, relation, from_key,
                     to_source_id, to_project_path, to_key, confidence, evidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT DO NOTHING
                """,
                edges,
            )
        return CodeRebuildReport(
            projects=len(repos), nodes=len(nodes), edges=len(edges), skipped=skipped
        )

    @staticmethod
    def _map_commit_of(
        repos: Sequence[RepoMap], source_id: str, project_path: str
    ) -> str:
        for repo in repos:
            if repo.source_id == source_id and repo.project_path == project_path:
                return repo.draft.commit
        # A cross edge is owned by a repository in the set by construction.
        return ""

    # -- read side: questions, bounded and filtered --------------------------

    def find_targets(
        self, query: str, *, caller: Caller, limit: int
    ) -> tuple[CodeNode, ...]:
        params = {"q": query, "limit": limit, **_caller_params(caller)}
        with self._connection.cursor() as cursor:
            # Exact hits ride the indexes; an endpoint path question also
            # scans the endpoint rows, normalized in Python -- the matching
            # rule lives in the domain, and endpoints are sparse.
            cursor.execute(
                f"""
                SELECT source_id, project_path, node_key, kind, label, evidence
                  FROM code_node n
                 WHERE (node_key = %(q)s OR label = %(q)s
                        OR kind = 'endpoint')
                   AND {_visible_sql("n")}
                 LIMIT %(limit)s
                """,
                params,
            )
            rows = cursor.fetchall()
        exact: list[CodeNode] = []
        paths: list[CodeNode] = []
        wanted = normalize_path(query)
        for row in rows:
            node = _row_to_node(row)
            if node.node_key == query or node.label == query:
                exact.append(node)
            elif node.kind == "endpoint" and wanted != "/" and normalize_path(node.label) == wanted:
                paths.append(node)
        # Exact matches first, then path matches -- deterministic order.
        return tuple(
            exact + paths
        )[:limit]

    def consumers_of(
        self, targets: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[ConsumerHit, ...]:
        if not targets:
            return ()
        # One named placeholder per end of every target: the hop reads only
        # the edges pointing into the nodes asked about.
        tuples = ", ".join(
            f"(%(t{i}s)s, %(t{i}p)s, %(t{i}k)s)" for i in range(len(targets))
        )
        params: dict[str, object] = {"limit": limit, **_caller_params(caller)}
        for i, target in enumerate(targets):
            params[f"t{i}s"] = target.source_id
            params[f"t{i}p"] = target.project_path
            params[f"t{i}k"] = target.node_key
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT e.source_id, e.project_path, e.relation, e.from_key,
                       e.to_source_id, e.to_project_path, e.to_key,
                       e.confidence, e.evidence,
                       n.node_key, n.kind, n.label, n.evidence AS node_evidence
                  FROM code_edge e
                  JOIN code_node n
                    ON n.source_id = e.source_id
                   AND n.project_path = e.project_path
                   AND n.node_key = e.from_key
                 WHERE (e.to_source_id, e.to_project_path, e.to_key)
                       IN ({tuples})
                   -- Every hop passes the filter: the consumer's source and
                   -- the target's source must both be visible, or the hop
                   -- reads not there (FR-ANS-04). The operator short-circuit
                   -- belongs to both ends -- the console sees every source.
                   AND {_visible_sql("e")}
                   AND (%(operator)s OR EXISTS (
                       SELECT 1 FROM source_visibility v
                        WHERE v.source_id = e.to_source_id
                          AND ((cardinality(v.roles) > 0 AND v.roles && %(roles)s::text[])
                            OR (cardinality(v.roles) = 0
                                AND (cardinality(v.groups) = 0 OR v.groups && %(groups)s::text[])))))
                 ORDER BY e.source_id, e.project_path, e.from_key, e.relation
                 LIMIT %(limit)s
                """,
                params,
            )
            rows = cursor.fetchall()
        hits = []
        for row in rows:
            hits.append(
                ConsumerHit(
                    consumer=CodeNode(
                        source_id=row["source_id"],
                        project_path=row["project_path"],
                        node_key=row["node_key"],
                        kind=row["kind"],
                        label=row["label"],
                        evidence=Evidence.model_validate(row["node_evidence"]),
                    ),
                    relation=row["relation"],
                    confidence=row["confidence"],
                    evidence=Evidence.model_validate(row["evidence"]),
                )
            )
        return tuple(hits)

    def successors_of(
        self, targets: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[ConsumerHit, ...]:
        """The downstream hop: edges whose `from` end is a target, returning
        the node at the `to` end. Same both-ends visibility rule as
        `consumers_of`; `consumer` is the node at the other end of the edge."""
        if not targets:
            return ()
        tuples = ", ".join(
            f"(%(t{i}s)s, %(t{i}p)s, %(t{i}k)s)" for i in range(len(targets))
        )
        params: dict[str, object] = {"limit": limit, **_caller_params(caller)}
        for i, target in enumerate(targets):
            params[f"t{i}s"] = target.source_id
            params[f"t{i}p"] = target.project_path
            params[f"t{i}k"] = target.node_key
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT e.source_id, e.project_path, e.relation, e.from_key,
                       e.to_source_id, e.to_project_path, e.to_key,
                       e.confidence, e.evidence,
                       n.node_key, n.kind, n.label, n.evidence AS node_evidence
                  FROM code_edge e
                  JOIN code_node n
                    ON n.source_id = e.to_source_id
                   AND n.project_path = e.to_project_path
                   AND n.node_key = e.to_key
                 WHERE (e.source_id, e.project_path, e.from_key)
                       IN ({tuples})
                   AND {_visible_sql("e")}
                   AND (%(operator)s OR EXISTS (
                       SELECT 1 FROM source_visibility v
                        WHERE v.source_id = e.to_source_id
                          AND ((cardinality(v.roles) > 0 AND v.roles && %(roles)s::text[])
                            OR (cardinality(v.roles) = 0
                                AND (cardinality(v.groups) = 0 OR v.groups && %(groups)s::text[])))))
                 ORDER BY e.to_source_id, e.to_project_path, e.to_key, e.relation
                 LIMIT %(limit)s
                """,
                params,
            )
            rows = cursor.fetchall()
        hits = []
        for row in rows:
            hits.append(
                ConsumerHit(
                    consumer=CodeNode(
                        source_id=row["to_source_id"],
                        project_path=row["to_project_path"],
                        node_key=row["node_key"],
                        kind=row["kind"],
                        label=row["label"],
                        evidence=Evidence.model_validate(row["node_evidence"]),
                    ),
                    relation=row["relation"],
                    confidence=row["confidence"],
                    evidence=Evidence.model_validate(row["evidence"]),
                )
            )
        return tuple(hits)

    # -- the fact layer: inferred claims and the human lens -------------------

    def project_graph(self, source_id: str, *, limit: int) -> ProjectGraph:
        with self._connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT source_id, project_path, node_key, kind, label, evidence
                  FROM code_node WHERE source_id = %s
                 ORDER BY node_key LIMIT %s
                """,
                (source_id, limit),
            )
            nodes = tuple(_row_to_node(row) for row in cursor.fetchall())
            cursor.execute(
                """
                SELECT source_id, project_path, relation, from_key,
                       to_source_id, to_project_path, to_key, confidence, evidence
                  FROM code_edge WHERE source_id = %s
                 ORDER BY from_key, to_key LIMIT %s
                """,
                (source_id, limit),
            )
            edges = tuple(
                CodeEdge(
                    source_id=row["source_id"], project_path=row["project_path"],
                    relation=row["relation"], from_key=row["from_key"],
                    to_source_id=row["to_source_id"],
                    to_project_path=row["to_project_path"], to_key=row["to_key"],
                    confidence=row["confidence"],
                    evidence=Evidence.model_validate(row["evidence"]),
                )
                for row in cursor.fetchall()
            )
        return ProjectGraph(nodes=nodes, edges=edges)

    def source_has_facts(self, source_id: str) -> bool:
        with self._connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM fact WHERE %s = ANY(repos) LIMIT 1", (source_id,)
            )
            return cursor.fetchone() is not None

    def upsert_facts(self, facts: Sequence[FactDraft]) -> FactWriteReport:
        if not facts:
            return FactWriteReport()
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO fact
                    (fact_key, kind, subject, object, grade, confidence,
                     repos, evidence, conditions, evidence_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (fact_key) DO UPDATE SET
                    kind = EXCLUDED.kind, subject = EXCLUDED.subject,
                    object = EXCLUDED.object, grade = EXCLUDED.grade,
                    confidence = EXCLUDED.confidence, repos = EXCLUDED.repos,
                    evidence = EXCLUDED.evidence, conditions = EXCLUDED.conditions,
                    evidence_at = EXCLUDED.evidence_at, updated_at = now()
                """,
                [
                    (
                        fact.key, fact.kind, fact.subject, fact.object, fact.grade.value,
                        fact.confidence, list(fact.repos), _evidence_json(fact.evidence),
                        list(fact.conditions), fact.evidence_at,
                    )
                    for fact in facts
                ],
            )
            # Eager clear: a decision judged an older evidence version stops
            # applying the moment the fact moves -- cleared here, at index
            # time, so no old decision ever masks a new version (FR-FCT-04,
            # FR-COR-04). The read guard in review_facts/live_facts_for is
            # the second half of the same rule.
            cursor.execute(
                """
                DELETE FROM review_decision d
                 USING fact f
                 WHERE d.item_kind = 'fact' AND d.item_key = f.fact_key
                   AND d.evidence_at <> f.evidence_at
                   AND f.fact_key = ANY(%s)
                """,
                ([fact.key for fact in facts],),
            )
            cleared = cursor.rowcount
        return FactWriteReport(stored=len(facts), decisions_cleared=cleared)

    def get_fact(self, key: str) -> FactDraft | None:
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"SELECT {_FACT_COLUMNS} FROM fact WHERE fact_key = %s", (key,)
            )
            row = cursor.fetchone()
        return _row_to_fact(row) if row else None

    def store_decision(self, decision: Decision) -> None:
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO review_decision
                    (item_kind, item_key, action, correction, evidence_at, decided_by)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (item_kind, item_key) DO UPDATE SET
                    action = EXCLUDED.action, correction = EXCLUDED.correction,
                    evidence_at = EXCLUDED.evidence_at,
                    decided_by = EXCLUDED.decided_by, decided_at = now()
                """,
                (
                    decision.item_kind, decision.item_key, decision.action.value,
                    decision.correction, decision.evidence_at, decision.decided_by,
                ),
            )

    def review_facts(
        self, *, caller: Caller, limit: int
    ) -> tuple[ReviewRow, ...]:
        params = {"limit": limit, **_caller_params(caller)}
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT f.fact_key, f.kind, f.subject, f.object, f.grade, f.confidence,
                       f.repos, f.evidence, f.conditions, f.evidence_at,
                       d.action AS d_action, d.correction,
                       d.evidence_at AS d_evidence_at, d.decided_by, d.decided_at
                  FROM fact f
                  LEFT JOIN review_decision d
                    ON d.item_kind = 'fact' AND d.item_key = f.fact_key
                 WHERE f.grade = 'inferred'
                   AND {_all_repos_visible_sql("f.repos")}
                 ORDER BY COALESCE(d.evidence_at = f.evidence_at, FALSE), f.fact_key
                 LIMIT %(limit)s
                """,
                params,
            )
            rows = cursor.fetchall()
        out: list[ReviewRow] = []
        for row in rows:
            decision = None
            if row["d_action"] is not None and row["d_evidence_at"] == row["evidence_at"]:
                # The read guard: a decision whose evidence version moved
                # reads as none -- pending is the absence of an applying
                # decision, never a state to clear (FR-COR-04).
                decision = Decision(
                    item_kind="fact", item_key=row["fact_key"],
                    action=row["d_action"], correction=row["correction"],
                    evidence_at=row["d_evidence_at"], decided_by=row["decided_by"],
                    decided_at=row["decided_at"],
                )
            out.append(ReviewRow(fact=_row_to_fact(row), decision=decision))
        return tuple(out)

    def live_facts_for(
        self, nodes: Sequence[CodeNode], *, caller: Caller, limit: int
    ) -> tuple[FactDraft, ...]:
        if not nodes:
            return ()
        names = sorted({n.node_key for n in nodes} | {n.label for n in nodes})
        params = {"names": names, "limit": limit, **_caller_params(caller)}
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT f.fact_key, f.kind, f.subject, f.object, f.grade, f.confidence,
                       f.repos, f.evidence, f.conditions, f.evidence_at
                  FROM fact f
                  LEFT JOIN review_decision d
                    ON d.item_kind = 'fact' AND d.item_key = f.fact_key
                 WHERE (f.subject = ANY(%(names)s) OR f.object = ANY(%(names)s))
                   AND {_all_repos_visible_sql("f.repos")}
                   -- Live means: explicit-grade, or judged and not rejected.
                   -- An unjudged inferred fact is still waiting in the queue
                   -- (FR-FCT-02); a rejected one is excluded but its row
                   -- stays (FR-COR-04).
                   AND (f.grade = 'explicit'
                        OR (d.action IS NOT NULL AND d.evidence_at = f.evidence_at
                            AND d.action <> 'reject'))
                 ORDER BY f.fact_key
                 LIMIT %(limit)s
                """,
                params,
            )
            rows = cursor.fetchall()
        return tuple(_row_to_fact(row) for row in rows)


def _row_to_node(row: dict) -> CodeNode:
    return CodeNode(
        source_id=row["source_id"],
        project_path=row["project_path"],
        node_key=row["node_key"],
        kind=row["kind"],
        label=row["label"],
        evidence=Evidence.model_validate(row["evidence"]),
    )
