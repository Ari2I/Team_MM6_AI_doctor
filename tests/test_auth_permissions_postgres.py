"""Проверка реального SQL выдачи прав, включая прямой доступ к partition."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from tests.test_auth_schema_postgres import auth_connection as auth_connection

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


def test_runtime_insert_only_reader_select_only(auth_connection: Connection) -> None:
    can_create_roles = auth_connection.scalar(
        text("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname=current_user")
    )
    if not can_create_roles:
        pytest.skip("Проверка ролей требует CREATEROLE в изолированной тестовой БД")
    runtime = "auth_runtime_" + uuid4().hex
    reader = "auth_reader_" + uuid4().hex
    schema = auth_connection.scalar(text("SELECT current_schema()"))
    original_role = auth_connection.scalar(text("SELECT current_user"))
    for role in (runtime, reader):
        auth_connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
        # Enables SET ROLE for non-superuser migration owners on PostgreSQL 16.
        auth_connection.execute(text(f'GRANT "{role}" TO "{original_role}"'))
    source = (Path(__file__).parents[1] / "scripts/auth_db_permissions.sql").read_text()
    source = "\n".join(
        line
        for line in source.splitlines()
        if not line.startswith("\\")
        and "\\gset" not in line
        and line.strip() not in {"BEGIN;", "COMMIT;"}
    )
    # Substitute only known random test identifiers in the actual shipped psql script.
    source = source.replace(":'runtime_role'", f"'{runtime}'")
    source = source.replace(":'audit_reader_role'", f"'{reader}'")
    source = source.replace(':"runtime_role"', f'"{runtime}"')
    source = source.replace(':"audit_reader_role"', f'"{reader}"')
    source = source.replace(':"auth_schema"', f'"{schema}"')
    auth_connection.execute(text(source))
    auth_connection.execute(text(f'SET LOCAL ROLE "{runtime}"'))
    auth_connection.execute(
        text(
            "INSERT INTO audit_events (action,object_type,outcome) "
            "VALUES ('account.created','user','success')"
        )
    )
    denied = [
        "SELECT * FROM audit_events",
        "SELECT * FROM audit_events_default",
        "UPDATE audit_events SET outcome='failure'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
        "TRUNCATE audit_events_default",
        "DROP TABLE audit_events",
        "ALTER TABLE audit_events DISABLE TRIGGER ALL",
        "INSERT INTO audit_events (id,action,object_type,outcome) "
        "VALUES (gen_random_uuid(),'account.created','user','success')",
        "INSERT INTO audit_events_default (action,object_type,outcome) "
        "VALUES ('account.created','user','success')",
    ]
    for statement in denied:
        with auth_connection.begin_nested() as savepoint:
            with pytest.raises(DBAPIError):
                auth_connection.execute(text(statement))
            savepoint.rollback()
    auth_connection.execute(text("RESET ROLE"))
    auth_connection.execute(text(f'SET LOCAL ROLE "{reader}"'))
    assert auth_connection.scalar(text("SELECT count(*) FROM audit_events")) == 1
    with auth_connection.begin_nested() as savepoint:
        with pytest.raises(DBAPIError):
            auth_connection.execute(
                text(
                    "INSERT INTO audit_events (action,object_type,outcome) "
                    "VALUES ('account.created','user','success')"
                )
            )
        savepoint.rollback()
    auth_connection.execute(text("RESET ROLE"))
