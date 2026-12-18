"""`kb init` against a real Postgres: roles, schema, grants (FR-INI-01..03)."""

from __future__ import annotations

import pytest

psycopg = pytest.importorskip("psycopg")

from psycopg.conninfo import make_conninfo  # noqa: E402

from kb.adapters.outbound.postgres_store import PostgresEntryStore  # noqa: E402
from kb.adapters.outbound.provisioning import provision  # noqa: E402

DATABASE = "kb_init_test"


@pytest.fixture()
def fresh(dsn):
    """An empty database, and the DSNs to reach it as the owner and as each role."""
    maintenance = make_conninfo(dsn, dbname="postgres")
    with psycopg.connect(maintenance, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {DATABASE}")
    owner = make_conninfo(dsn, dbname=DATABASE)
    store = PostgresEntryStore.connect(owner)
    try:
        yield store, owner
    finally:
        store.close()
        with psycopg.connect(maintenance, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")


def connect_as(owner_dsn, role, password):
    return psycopg.connect(make_conninfo(owner_dsn, user=role, password=password), autocommit=True)


def test_init_creates_the_reader_and_applies_the_schema(fresh):
    # Covers: FR-INI-01, FR-INI-02
    store, owner = fresh
    report = provision(store, reader_password="reader-pw")
    assert report["roles"]["kb_reader"] in {"created", "updated"}  # roles outlive databases
    assert "kb_admin" not in report["roles"]
    assert report["migrations_applied"] == ["001_schema.sql",
                                            "002_source_visibility_roles.sql",
                                            "003_graph.sql",
                                            "004_run_log.sql",
                                            "005_code_graph.sql",
                                            "006_run_progress.sql"]
    with connect_as(owner, "kb_reader", "reader-pw") as conn:
        assert conn.execute("SELECT count(*) FROM entry").fetchone()[0] == 0


def test_the_console_role_exists_only_when_a_password_is_given(fresh):
    # Covers: FR-INI-01
    store, owner = fresh
    assert "kb_admin" not in provision(store, reader_password="r")["roles"]

    report = provision(store, reader_password="r", admin_password="a-pw")
    assert report["roles"]["kb_admin"] in {"created", "updated"}
    with connect_as(owner, "kb_admin", "a-pw") as conn:
        assert conn.execute("SELECT count(*) FROM form_record").fetchone()[0] == 0


def test_a_rerun_changes_nothing_but_resets_passwords(fresh):
    # Covers: FR-INI-01, FR-INI-02, FR-INI-03
    store, owner = fresh
    provision(store, reader_password="old")
    again = provision(store, reader_password="new")
    assert again["roles"] == {"kb_reader": "updated"}
    assert again["migrations_applied"] == [], "a recorded migration is not applied twice"
    with connect_as(owner, "kb_reader", "new") as conn:
        conn.execute("SELECT 1 FROM entry LIMIT 1")
    with pytest.raises(psycopg.OperationalError):
        connect_as(owner, "kb_reader", "old")


def test_each_role_may_do_only_what_it_is_for(fresh):
    # Covers: FR-INI-03
    store, owner = fresh
    provision(store, reader_password="r", admin_password="a")

    with connect_as(owner, "kb_reader", "r") as reader:
        reader.execute("INSERT INTO search_miss (query, at) VALUES ('nothing', now())")
        reader.execute("INSERT INTO refresh_queue (entry_id) VALUES ('x:1')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("DELETE FROM entry")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("INSERT INTO form_record (slug, title, body) VALUES ('a', '{}', 'b')")

    with connect_as(owner, "kb_admin", "a") as admin:
        admin.execute("INSERT INTO form_record (slug, title, body) VALUES ('a', '{}', 'b')")
        admin.execute("SELECT count(*) FROM entry")  # reads everything
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            admin.execute("DELETE FROM entry")  # but never writes the catalog
