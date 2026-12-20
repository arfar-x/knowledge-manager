"""`GraphStore` backed by Postgres -- the derived graph layer's tables.

The same rules as `PostgresEntryStore`: visibility is a `WHERE` inside the
query, never a step callers remember (FR-CHK-06, FR-REL-06); a rebuild runs
in one transaction so a reader sees the old graph or the new one, never half
(FR-REL-04); and every JSONB value crosses the boundary as a validated model,
never a bare dict -- triples are parsed into `Edge` values on read and were
validated before write (constitution III).
"""

from __future__ import annotations

import json
import logging
from typing import Iterable, Sequence

import psycopg
from psycopg.rows import dict_row
from pydantic import ValidationError

from kb.application.ports.graph_store import Neighbor, NodeCounts, RebuildReport, TopNode
from kb.domain.graph import Chunk, Edge, Extraction

logger = logging.getLogger("kb.graph")

#: The visibility predicate the catalog's queries use, as a function of the
#: entry alias: a source that names roles is visible only to a caller holding
#: one (its groups then ignored); otherwise the group rule; no row = not
#: visible (FR-VIS-06/13). Repeated per endpoint because a graph edge is
#: served only when **both** endpoints are visible (FR-REL-06).
def _visible_sql(alias: str) -> str:
    return f"""(
    %(operator)s
    OR EXISTS (
        SELECT 1 FROM source_visibility v WHERE v.source_id = {alias}.source_id
          AND ((cardinality(v.roles) > 0 AND v.roles && %(roles)s::text[])
            OR (cardinality(v.roles) = 0
                AND (cardinality(v.groups) = 0 OR v.groups && %(groups)s::text[])))))
"""


class PostgresGraphStore:
    """Implements `kb.application.ports.GraphStore`."""

    def __init__(self, connection: psycopg.Connection) -> None:
        self._connection = connection
        self._connection.row_factory = dict_row

    # -- write side ----------------------------------------------------------
    def put_chunks(self, entry_id: str, chunks: Sequence[Chunk]) -> None:
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute("DELETE FROM graph_chunk WHERE entry_id = %s", (entry_id,))
            cursor.executemany(
                "INSERT INTO graph_chunk (entry_id, position, text) VALUES (%s, %s, %s)",
                [(entry_id, chunk.position, chunk.text) for chunk in chunks],
            )

    def put_edges(self, prov_entry_id: str, edges: Sequence[Edge]) -> None:
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM graph_edge WHERE prov_entry_id = %s", (prov_entry_id,)
            )
            cursor.executemany(
                """
                INSERT INTO graph_edge
                    (kind, subject_entry_id, object_entry_id, prov_entry_id, prov_position)
                VALUES (%(kind)s, %(subject)s, %(object)s, %(prov)s, %(pos)s)
                ON CONFLICT DO NOTHING
                """,
                [
                    {
                        "kind": edge.kind,
                        "subject": edge.subject_entry_id,
                        "object": edge.object_entry_id,
                        "prov": edge.prov_entry_id,
                        "pos": edge.prov_position,
                    }
                    for edge in edges
                ],
            )

    def drop_entry_graph(self, entry_ids: Iterable[str]) -> int:
        ids = list(entry_ids)
        if not ids:
            return 0
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) AS n FROM entry e
                 WHERE e.id = ANY(%(ids)s)
                   AND (EXISTS (SELECT 1 FROM graph_chunk c WHERE c.entry_id = e.id)
                     OR EXISTS (SELECT 1 FROM graph_extraction x WHERE x.entry_id = e.id)
                     OR EXISTS (SELECT 1 FROM graph_edge g
                                 WHERE g.subject_entry_id = e.id
                                    OR g.object_entry_id = e.id
                                    OR g.prov_entry_id = e.id))
                """,
                {"ids": ids},
            )
            had = cursor.fetchone()["n"]
            cursor.execute(
                """
                DELETE FROM graph_edge g
                 USING entry e
                 WHERE e.id = ANY(%(ids)s)
                   AND (g.subject_entry_id = e.id OR g.object_entry_id = e.id
                        OR g.prov_entry_id = e.id)
                """,
                {"ids": ids},
            )
            cursor.execute(
                "DELETE FROM graph_chunk WHERE entry_id = ANY(%s)", (ids,)
            )
            cursor.execute(
                "DELETE FROM graph_extraction WHERE entry_id = ANY(%s)", (ids,)
            )
        return had

    def put_extraction(self, extraction: Extraction) -> None:
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO graph_extraction
                    (entry_id, content_hash, vocab_version, triples, model, rejected_count)
                VALUES (%(id)s, %(hash)s, %(vocab)s, %(triples)s, %(model)s, %(rejected)s)
                ON CONFLICT (entry_id, content_hash, vocab_version) DO UPDATE SET
                    triples = EXCLUDED.triples, model = EXCLUDED.model,
                    rejected_count = EXCLUDED.rejected_count
                """,
                {
                    "id": extraction.entry_id,
                    "hash": extraction.content_hash,
                    "vocab": extraction.vocab_version,
                    # Validated edges, stored as JSON -- never raw model text.
                    "triples": json.dumps(
                        [edge.model_dump(mode="json") for edge in extraction.triples]
                    ),
                    "model": extraction.model,
                    "rejected": extraction.rejected_count,
                },
            )

    def get_extraction(
        self, entry_id: str, content_hash: str, vocab_version: str
    ) -> Extraction | None:
        with self._connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT triples, model, rejected_count FROM graph_extraction
                 WHERE entry_id = %(id)s AND content_hash = %(hash)s
                   AND vocab_version = %(vocab)s
                """,
                {"id": entry_id, "hash": content_hash, "vocab": vocab_version},
            )
            row = cursor.fetchone()
        if row is None:
            return None
        try:
            triples = tuple(Edge.model_validate(item) for item in row["triples"])
        except ValidationError:
            # A row this table's writer cannot have produced: treated as a
            # miss, so the document is re-extracted rather than served wrong.
            logger.warning("graph_extraction row for %s failed validation; re-extracting", entry_id)
            return None
        return Extraction(
            entry_id=entry_id,
            content_hash=content_hash,
            vocab_version=vocab_version,
            triples=triples,
            model=row["model"],
            rejected_count=row["rejected_count"],
        )

    def prune_stale_extractions(
        self, entry_id: str, *, content_hash: str, vocab_version: str
    ) -> int:
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM graph_extraction
                 WHERE entry_id = %(id)s
                   AND NOT (content_hash = %(hash)s AND vocab_version = %(vocab)s)
                """,
                {"id": entry_id, "hash": content_hash, "vocab": vocab_version},
            )
            return cursor.rowcount

    # -- read side -----------------------------------------------------------
    def top_nodes(self, *, limit: int, query: str | None = None) -> tuple[TopNode, ...]:
        # A term matches any language of the title; position() keeps the term
        # literal, so a user's % or _ is never a wildcard, and a substring is
        # the phrase match (FR-GRV-05). Exact titles rank first, then degree.
        titles = "jsonb_each(COALESCE(e.data->'title', '{}'::jsonb)) AS t(lang, val)"
        params: dict[str, object] = {"limit": limit}
        match = exact_first = ""
        if query:
            params["q"] = query
            match = f"""
                 AND EXISTS (SELECT 1 FROM {titles}
                              WHERE position(lower(%(q)s) IN lower(val #>> '{{}}')) > 0)"""
            exact_first = (
                f"(EXISTS (SELECT 1 FROM {titles} "
                f"WHERE lower(val #>> '{{}}') = lower(%(q)s))) DESC, "
            )
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT e.id, e.data, count(g.id) AS degree
                  FROM entry e
                  LEFT JOIN graph_edge g
                    ON g.subject_entry_id = e.id OR g.object_entry_id = e.id
                 WHERE e.deleted_at IS NULL{match}
                 GROUP BY e.id, e.data
                -- Ties break by entry id, so two identical overviews agree.
                 ORDER BY {exact_first}degree DESC, e.id ASC
                 LIMIT %(limit)s
                """,
                params,
            )
            return tuple(
                TopNode(
                    entry_id=row["id"],
                    # JSONB arrives decoded: psycopg hands back the dict.
                    title=dict((row["data"] or {}).get("title") or {}),
                    degree=row["degree"],
                )
                for row in cursor.fetchall()
            )

    def neighbors(
        self,
        entry_id: str,
        *,
        kinds: Sequence[str] | None = None,
        limit: int,
        offset: int = 0,
        caller,  # noqa: ANN001 - kb.domain.visibility.Caller
    ) -> tuple[Neighbor, ...]:
        params = {
            "id": entry_id,
            "kinds": list(kinds) if kinds else None,
            "limit": limit,
            "offset": offset,
            "operator": caller.operator,
            "roles": sorted(caller.roles),
            "groups": sorted(caller.groups),
        }
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT g.kind, g.subject_entry_id, g.object_entry_id,
                       g.prov_entry_id, g.prov_position
                  FROM graph_edge g
                  JOIN entry subj ON subj.id = g.subject_entry_id
                  JOIN entry obj ON obj.id = g.object_entry_id
                 WHERE (g.subject_entry_id = %(id)s OR g.object_entry_id = %(id)s)
                   AND (%(kinds)s::text[] IS NULL OR g.kind = ANY (%(kinds)s::text[]))
                   -- Both endpoints visible, or the edge does not exist for
                   -- this caller (FR-REL-06); a deleted endpoint's edge is
                   -- not served, not even between syncs (FR-REL-09).
                   AND subj.deleted_at IS NULL AND {_visible_sql("subj")}
                   AND obj.deleted_at IS NULL AND {_visible_sql("obj")}
                 ORDER BY g.kind, g.subject_entry_id, g.object_entry_id
                 LIMIT %(limit)s OFFSET %(offset)s
                """,
                params,
            )
            found = []
            for row in cursor.fetchall():
                edge = Edge.model_validate(dict(row))
                if edge.subject_entry_id == entry_id:
                    direction, other = "out", edge.object_entry_id
                else:
                    direction, other = "in", edge.subject_entry_id
                found.append(Neighbor(edge=edge, direction=direction, other_entry_id=other))
            return tuple(found)

    def chunks_of(self, entry_id: str, *, limit: int) -> tuple[Chunk, ...]:
        with self._connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT entry_id, position, text FROM graph_chunk
                 WHERE entry_id = %s
                 ORDER BY position
                 LIMIT %s
                """,
                (entry_id, limit),
            )
            return tuple(Chunk.model_validate(dict(row)) for row in cursor.fetchall())

    def node_counts(self, entry_id: str) -> NodeCounts | None:
        with self._connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM entry WHERE id = %s", (entry_id,))
            if cursor.fetchone() is None:
                return None
            cursor.execute(
                "SELECT count(*) AS n FROM graph_chunk WHERE entry_id = %s", (entry_id,)
            )
            chunks = cursor.fetchone()["n"]
            cursor.execute(
                """
                SELECT count(*) AS n FROM graph_edge
                 WHERE subject_entry_id = %s OR object_entry_id = %s
                """,
                (entry_id, entry_id),
            )
            return NodeCounts(chunks=chunks, edges=cursor.fetchone()["n"])

    def rebuild_all(self) -> RebuildReport:
        """Recompute the edge layer from the surviving extraction cache, in
        one transaction (FR-REL-04).

        Chunk rows are the derived document text itself and cannot be
        recomputed without the sources -- a sync replaces them, so a rebuild
        leaves them as they are. Cache rows whose entry is gone, soft-deleted,
        or changed since (a new `content_hash`) are skipped: the next sync
        re-extracts them, and pruning keeps the table honest (FR-REL-08/09).
        """
        with self._connection.transaction(), self._connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT x.entry_id, x.content_hash, x.triples
                  FROM graph_extraction x
                  JOIN entry e ON e.id = x.entry_id
                 WHERE e.deleted_at IS NULL
                """
            )
            rows = cursor.fetchall()
            rebuilt: dict[tuple, Edge] = {}
            skipped = 0
            live_entries: set[str] = set()
            for row in rows:
                current = self._current_hash(cursor, row["entry_id"])
                if current is None or current != row["content_hash"]:
                    # The document moved on since the cache was written: the
                    # next sync re-extracts it, and this row serves nothing.
                    skipped += 1
                    continue
                try:
                    triples = tuple(Edge.model_validate(item) for item in row["triples"])
                except ValidationError:
                    skipped += 1
                    continue
                live_entries.add(row["entry_id"])
                for edge in triples:
                    key = (
                        edge.kind, edge.subject_entry_id, edge.object_entry_id,
                        edge.prov_entry_id, edge.prov_position,
                    )
                    rebuilt.setdefault(key, edge)
            cursor.execute("DELETE FROM graph_edge")
            cursor.executemany(
                """
                INSERT INTO graph_edge
                    (kind, subject_entry_id, object_entry_id, prov_entry_id, prov_position)
                VALUES (%(kind)s, %(subject)s, %(object)s, %(prov)s, %(pos)s)
                ON CONFLICT DO NOTHING
                """,
                [
                    {
                        "kind": edge.kind,
                        "subject": edge.subject_entry_id,
                        "object": edge.object_entry_id,
                        "prov": edge.prov_entry_id,
                        "pos": edge.prov_position,
                    }
                    for edge in rebuilt.values()
                ],
            )
        return RebuildReport(
            entries=len(live_entries), edges=len(rebuilt), skipped=skipped
        )

    @staticmethod
    def _current_hash(cursor: psycopg.Cursor, entry_id: str) -> str | None:
        """The entry's current content hash -- what a cache row must still
        match to be reused (FR-REL-08). Read from the row's own JSON, the
        same way the funnel computed it."""
        cursor.execute(
            "SELECT data FROM entry WHERE id = %s AND deleted_at IS NULL", (entry_id,)
        )
        row = cursor.fetchone()
        # JSONB arrives decoded: psycopg hands back the dict.
        return (row["data"] or {}).get("content_hash") if row else None