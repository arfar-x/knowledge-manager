"""The review queue's database boundary (specs/010-cross-repo-facts, US3).

The console's write path over generated data is exactly one table:
`sync_request` (FR-COR-02). The route-set half of that claim lives in
tests/adapters/test_admin_review.py, where the routes are the thing under
test; this file proves the database half -- what the console's role may
write into the queue, and what only the scheduler may touch.
"""

from __future__ import annotations

import pytest

psycopg = pytest.importorskip("psycopg")

PASSWORD = "kb-admin-test-only"


@pytest.fixture()
def admin(store, dsn):
    """A connection as `kb_admin`, with the grants applied the way `kb init` does."""
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    from kb.adapters.outbound.provisioning import provision

    provision(store, reader_password="reader-test-only", admin_password=PASSWORD)

    connection = psycopg.connect(
        make_conninfo(dsn, user="kb_admin", password=PASSWORD), autocommit=True
    )
    connection.row_factory = dict_row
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


# Covers: FR-COR-02
def test_the_console_can_queue_a_review_decision(admin, store):
    # The decision is a queue row, payload and all: the console's one write
    # path over generated data, exactly as a source request is written.
    admin.execute(
        "INSERT INTO sync_request (kind, source_id, payload)"
        " VALUES ('review_fact', '*',"
        " '{\"fact_key\": \"k1\", \"action\": \"accept\"}'::jsonb)"
    )
    row = admin.execute(
        "SELECT kind, payload FROM sync_request WHERE kind = 'review_fact'"
    ).fetchone()
    assert row["kind"] == "review_fact"
    assert row["payload"] == {"fact_key": "k1", "action": "accept"}


# Covers: FR-COR-03
def test_a_queued_decision_is_immutable_for_the_console(admin, store):
    # What a request asks for is fixed once it is made -- the payload with
    # it. The scheduler (the owner role) is the one process that may blank
    # the instructions; the console's grants do not reach that column.
    admin.execute(
        "INSERT INTO sync_request (kind, source_id, payload)"
        " VALUES ('review_fact', '*',"
        " '{\"fact_key\": \"k1\", \"action\": \"correct\","
        " \"instructions\": \"words only for one round\"}'::jsonb)"
    )
    assert _refused(
        admin, "UPDATE sync_request SET payload = payload - 'instructions'"
    )
    assert _refused(admin, "UPDATE sync_request SET payload = '{}'::jsonb")


# Covers: FR-COR-02, FR-COR-04
def test_the_console_reads_the_facts_and_decisions_it_may_not_write(admin, store):
    # The queue view reads both tables; the writes are refused. The hard
    # half of SC-008, from the console's own role.
    admin.execute("SELECT count(*) FROM fact").fetchone()
    admin.execute("SELECT count(*) FROM review_decision").fetchone()
    for table in ("code_map", "code_node", "code_edge", "fact", "review_decision"):
        assert _refused(admin, f"DELETE FROM {table}"), table
    assert _refused(
        admin,
        "INSERT INTO fact (fact_key, kind, subject, object, grade, confidence,"
        " repos, evidence, evidence_at) VALUES ('k', 'consumes', 's', 'o',"
        " 'inferred', 0.5, '{}', '{}', 'c')",
    )
    assert _refused(
        admin,
        "INSERT INTO review_decision (item_kind, item_key, action, evidence_at,"
        " decided_by) VALUES ('fact', 'k', 'reject', 'c', 'x')",
    )
