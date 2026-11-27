"""`kb init`: everything a fresh database and a fresh deployment need, once.

One idempotent operation, safe on every start and after every upgrade:

1. the database roles the processes connect as, with their passwords;
2. the schema (pending migrations);
3. each role's grants -- what makes the roles least-privilege (NFR-DEP-05);
4. the source configuration file, from the shipped template, when it is missing.

It runs as the database owner, because only the owner may create roles and grant
on its tables. Nothing else in the module does that.
"""

from __future__ import annotations

import shutil
from importlib import resources
from pathlib import Path
from typing import Any

from psycopg import sql

from kb.adapters.outbound.postgres_store import SQL_DIR, PostgresEntryStore

READER_ROLE = "kb_reader"
ADMIN_ROLE = "kb_admin"


def _ensure_role(connection: Any, role: str, password: str) -> str:
    """Create the role, or reset its password to the configured one. Returns
    which, so the report says what happened."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        exists = cursor.fetchone() is not None
        verb = "ALTER" if exists else "CREATE"
        cursor.execute(
            sql.SQL("{} ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.SQL(verb), sql.Identifier(role), sql.Literal(password)
            )
        )
    return "updated" if exists else "created"


def _apply_file(connection: Any, name: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute((SQL_DIR / name).read_text(encoding="utf-8"))


def scaffold_sources(path: Path) -> bool:
    """Write the template to `path` unless something is already there.

    A bind mount that Docker created as an empty directory (the usual accident
    when a file mount's source does not exist) is replaced; anything else is left
    exactly as the operator made it.
    """
    if path.is_dir():
        try:
            path.rmdir()
        except OSError as exc:
            raise RuntimeError(f"{path} is a non-empty directory where a file was expected") from exc
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    template = resources.files("kb").joinpath("resources/sources.yaml.example")
    with resources.as_file(template) as source:
        shutil.copyfile(source, path)
    return True


def provision(
    store: PostgresEntryStore,
    *,
    reader_password: str,
    admin_password: str | None = None,
    sources_file: Path | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {"roles": {}}
    connection = store.connection

    report["roles"][READER_ROLE] = _ensure_role(connection, READER_ROLE, reader_password)
    if admin_password:
        report["roles"][ADMIN_ROLE] = _ensure_role(connection, ADMIN_ROLE, admin_password)

    report["migrations_applied"] = store.migrate()

    _apply_file(connection, "grants.sql")
    if admin_password:
        _apply_file(connection, "grants_admin.sql")

    if sources_file is not None:
        report["sources_file"] = {
            "path": str(sources_file),
            "created": scaffold_sources(sources_file),
        }
    return report
