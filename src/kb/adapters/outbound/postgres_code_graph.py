"""`CodeGraphStore` backed by Postgres (specs/010-cross-repo-facts).

The write side is the indexing run's: `replace_map` stores the raw validated
map -- the rebuild source -- and `replace_graph` writes one project's derived
rows in a single transaction, so a reader sees the old layer or the new one,
never half (FR-CGR-05). `rebuild_all` is the other way in: it re-derives the
whole layer from the stored maps alone, through the same domain matching the
indexing use case runs, so there is one derivation, never two.
"""

from __future__ import annotations

import json
from typing import Sequence

import psycopg
from psycopg.rows import dict_row
from pydantic import ValidationError

from kb.application.ports.code_graph_store import (
    CodeRebuildReport,
)
from kb.domain.code_graph import (
    CodeEdge,
    CodeMapDraft,
    CodeNode,
    Evidence,
    RepoMap,
    cross_repo_edges,
)


def _evidence_json(evidence: Evidence) -> str:
    return json.dumps(evidence.model_dump())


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
