"""The admin console's tables and the role it connects as.

The role is the console's real boundary (FR-ADM-04): whatever the web code does
or fails to do, the database refuses a write to the catalog.
"""

from __future__ import annotations

from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

PASSWORD = "kb-admin-test-only"


@pytest.fixture()
def admin(store, dsn):
    """A connection as `kb_admin`, with the grants applied the way `kb init` does."""
    from psycopg.conninfo import make_conninfo

    from kb.adapters.outbound.provisioning import provision

    provision(store, reader_password="reader-test-only", admin_password=PASSWORD)

    connection = psycopg.connect(
        make_conninfo(dsn, user="kb_admin", password=PASSWORD), autocommit=True
    )
    try:
        yield connection
    finally:
        connection.close()


def _refused(connection, sql: str, params: tuple = ()) -> bool:
    try:
        connection.execute(sql, params)
    except psycopg.errors.InsufficientPrivilege:
        return True
    return False


# Covers: FR-ADM-04
def test_the_console_role_cannot_write_the_catalog(admin, store):
    catalog = {
        "entry": "updated_at",
        "entry_override": "updated_at",
        "entry_search": "type",
        "entry_content": "body",
        "source_checkpoint": "cursor",
        "sync_run": "error",
        "scheduler_heartbeat": "approved",
    }
    for table, column in catalog.items():
        assert _refused(admin, f"DELETE FROM {table}"), table
        assert _refused(admin, f"UPDATE {table} SET {column} = {column}"), table
    assert _refused(admin, "INSERT INTO source_checkpoint (source_id) VALUES ('x')")


# Covers: FR-ADM-04
def test_the_console_role_reads_everything_and_writes_its_own_tables(admin, store):
    for table in ("entry", "entry_content", "sync_run", "sync_request", "scheduler_heartbeat", "form_record"):
        admin.execute(f"SELECT count(*) FROM {table}").fetchone()

    admin.execute(
        "INSERT INTO form_record (slug, title, body) VALUES ('a', '{\"en\": \"A\"}', 'text')"
    )
    admin.execute("UPDATE form_record SET body = 'more' WHERE slug = 'a'")
    admin.execute("DELETE FROM form_record WHERE slug = 'a'")

    admin.execute(
        "INSERT INTO kb_source (id, kind, config) VALUES ('s', 'jira', '{}')"
    )
    admin.execute(
        "INSERT INTO kb_source_revision (action, actor, before_text, after_text, after_hash)"
        " VALUES ('create', 'admin', '', 'x', 'h')"
    )
    # History is append-only, even for the role that writes it.
    assert _refused(admin, "UPDATE kb_source_revision SET actor = 'someone'")
    assert _refused(admin, "DELETE FROM kb_source_revision")

    # Search misses: the console's own no-hit searches are gaps like any
    # tool's (FR-ADM-04), so the role may append -- and only append.
    admin.execute("INSERT INTO search_miss (query, at) VALUES ('nothing', now())")
    assert _refused(admin, "UPDATE search_miss SET query = 'other'")
    assert _refused(admin, "DELETE FROM search_miss")


# Covers: FR-ADM-04
def test_the_console_may_queue_and_cancel_but_not_rewrite_a_request(admin, store):
    admin.execute("INSERT INTO sync_request (kind, source_id, mode) VALUES ('sync', 's', 'full')")
    admin.execute("UPDATE sync_request SET status = 'cancelled', finished_at = now()")
    # What a request asks for is fixed once it is made.
    assert _refused(admin, "UPDATE sync_request SET source_id = 'other'")
    assert _refused(admin, "DELETE FROM sync_request")


# Covers: FR-GRV-04
def test_the_console_reads_but_cannot_write_the_graph(admin, store):
    # The graph is derived: only the sync funnel writes it, through the
    # owner. The console's view is read-only at the database level too --
    # whatever the web code does or fails to do.
    for table in ("graph_chunk", "graph_edge", "graph_extraction"):
        admin.execute(f"SELECT count(*) FROM {table}").fetchone()
        assert _refused(admin, f"DELETE FROM {table}")
    assert _refused(admin, "UPDATE graph_edge SET kind = 'x'")
    assert _refused(admin, "UPDATE graph_chunk SET text = 'x'")
    assert _refused(admin, "INSERT INTO graph_extraction (entry_id, content_hash, vocab_version, triples, model) VALUES ('x', 'h', 'v', '[]', 'm')")


def test_the_console_reads_but_cannot_write_the_code_layer(admin, store):
    # Covers: FR-COR-02  (the database half of SC-008)
    # The code layer is derived like the entry graph, and the decisions over
    # it enter only as sync_request rows: the console has no write path to
    # generated data at the database level either.
    for table in ("code_map", "code_node", "code_edge", "fact", "review_decision"):
        admin.execute(f"SELECT count(*) FROM {table}").fetchone()
        assert _refused(admin, f"DELETE FROM {table}"), table
    assert _refused(
        admin,
        "INSERT INTO code_node (source_id, project_path, commit, node_key, kind, label, evidence)"
        " VALUES ('s', 'p', 'c', 'k', 'function', 'l', '{}')",
    )
    assert _refused(admin, "UPDATE code_edge SET relation = 'x'")
    assert _refused(
        admin,
        "INSERT INTO fact (fact_key, kind, subject, object, grade, confidence, repos, evidence, evidence_at)"
        " VALUES ('k', 'consumes', 's', 'o', 'inferred', 0.5, '{}', '{}', 'c')",
    )
    assert _refused(
        admin,
        "INSERT INTO review_decision (item_kind, item_key, action, evidence_at, decided_by)"
        " VALUES ('fact', 'k', 'reject', 'c', 'x')",
    )


# The schema half of FR-SCH-08; the behavior is claimed in tests/adapters/test_scheduler.py.
def test_a_sync_run_row_can_exist_before_it_has_finished(store):
    with store._connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO sync_run (source_id, mechanism, started_at, status) "
            "VALUES ('s', 'incremental', now(), 'running') RETURNING finished_at, status, triggered_by"
        )
        row = cursor.fetchone()
    assert row["finished_at"] is None
    assert (row["status"], row["triggered_by"]) == ("running", "scheduled")
