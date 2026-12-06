"""Настоящий PostgreSQL: миграции в случайной схеме с откатом транзакции."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import AuditEvent, AuthPreSession, AuthThrottle, User, UserRole, UserSession

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


@pytest.fixture
def auth_connection() -> Iterator[Connection]:
    from app.db.session import engine

    with engine.connect() as connection, connection.begin() as transaction:
        schema = "auth_test_" + uuid4().hex
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        scripts = ScriptDirectory.from_config(
            Config(str(Path(__file__).parents[1] / "alembic.ini"))
        )
        with Operations.context(MigrationContext.configure(connection)):
            for revision in reversed(list(scripts.walk_revisions())):
                revision.module.upgrade()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def auth_session(auth_connection: Connection) -> Iterator[Session]:
    with Session(
        bind=auth_connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    ) as session:
        yield session


def add_user(session: Session, login: str = "synthetic.user") -> User:
    user = User(login=login, password_hash="synthetic-not-a-real-password", role=UserRole.SECRETARY)
    session.add(user)
    session.flush()
    return user


def add_event(session: Session, user: User | None = None) -> AuditEvent:
    event = AuditEvent(
        actor_user_id=user.id if user else None,
        action="account.created",
        object_type="user",
        outcome="success",
        details={"origin": "cli"},
    )
    session.add(event)
    session.flush()
    return event


def test_migration_roundtrip_preserves_existing_applications(auth_connection: Connection) -> None:
    scripts = ScriptDirectory.from_config(Config(str(Path(__file__).parents[1] / "alembic.ini")))
    migration = scripts.get_revision("f2a3b4c5d6e7").module
    identifier = uuid4()
    auth_connection.execute(
        text("INSERT INTO applications (id, filename) VALUES (:id, 'synthetic.xlsx')"),
        {"id": identifier},
    )
    assert auth_connection.scalar(text("SELECT created_by FROM applications")) is None
    with Operations.context(MigrationContext.configure(auth_connection)):
        migration.downgrade()
        assert "users" not in inspect(auth_connection).get_table_names()
        assert "created_by" not in {
            c["name"] for c in inspect(auth_connection).get_columns("applications")
        }
        migration.upgrade()
    assert auth_connection.scalar(text("SELECT id FROM applications")) == identifier
    assert auth_connection.scalar(text("SELECT created_by FROM applications")) is None


def test_downgrade_refuses_to_destroy_audit(auth_session: Session) -> None:
    add_event(auth_session)
    scripts = ScriptDirectory.from_config(Config(str(Path(__file__).parents[1] / "alembic.ini")))
    with auth_session.begin_nested() as savepoint:
        with pytest.raises(DBAPIError, match="requires export"):
            with Operations.context(MigrationContext.configure(auth_session.connection())):
                scripts.get_revision("f2a3b4c5d6e7").module.downgrade()
        savepoint.rollback()
    assert auth_session.scalar(select(AuditEvent.id)) is not None


@pytest.mark.parametrize("login", ["synthetic.user", "SYNTHETIC.USER", "юзер", "ab", "a" * 65])
def test_login_database_constraints(auth_session: Session, login: str) -> None:
    add_user(auth_session)
    with auth_session.begin_nested() as savepoint:
        with pytest.raises(DBAPIError):
            add_user(auth_session, login)
        savepoint.rollback()


@pytest.mark.parametrize("table", ["audit_events", "audit_events_default"])
@pytest.mark.parametrize(
    "operation", ["UPDATE {table} SET outcome='failure'", "DELETE FROM {table}", "TRUNCATE {table}"]
)
def test_audit_append_only_even_for_owner(
    auth_session: Session, table: str, operation: str
) -> None:
    user = add_user(auth_session)
    add_event(auth_session, user)
    with auth_session.begin_nested() as savepoint:
        with pytest.raises(DBAPIError, match="append-only"):
            auth_session.execute(text(operation.format(table=table)))
        savepoint.rollback()
    assert auth_session.scalar(select(AuditEvent.actor_user_id)) == user.id


def test_users_cannot_be_deleted_and_owner_fk_is_checked(auth_session: Session) -> None:
    user = add_user(auth_session)
    add_event(auth_session, user)
    for sql, params in [
        ("DELETE FROM users WHERE id=:id", {"id": user.id}),
        (
            "INSERT INTO applications (id, filename, created_by) VALUES (:id, 'synthetic', :owner)",
            {"id": uuid4(), "owner": uuid4()},
        ),
    ]:
        with auth_session.begin_nested() as savepoint:
            with pytest.raises(DBAPIError):
                auth_session.execute(text(sql), params)
            savepoint.rollback()


def session_row(user: User) -> UserSession:
    now = datetime.now(UTC)
    return UserSession(
        user_id=user.id,
        token_hash=b"t" * 32,
        csrf_token_hash=b"c" * 32,
        created_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=30),
        absolute_expires_at=now + timedelta(hours=12),
        created_ip="127.0.0.1",
        user_agent="test",
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("token_hash", b"short"),
        ("csrf_token_hash", b"short"),
        ("user_id", None),
        ("user_agent", "x" * 257),
        ("idle_expires_at", datetime(2000, 1, 1, tzinfo=UTC)),
        ("absolute_expires_at", datetime(2000, 1, 1, tzinfo=UTC)),
    ],
)
def test_session_constraints(auth_session: Session, field: str, value: object) -> None:
    user = add_user(auth_session)
    with auth_session.begin_nested() as savepoint:
        item = session_row(user)
        setattr(item, field, value)
        auth_session.add(item)
        with pytest.raises(DBAPIError):
            auth_session.flush()
        savepoint.rollback()


def test_session_tokens_are_unique(auth_session: Session) -> None:
    user = add_user(auth_session)
    auth_session.add(session_row(user))
    auth_session.flush()
    with auth_session.begin_nested() as savepoint:
        auth_session.add(session_row(user))
        with pytest.raises(DBAPIError):
            auth_session.flush()
        savepoint.rollback()


def test_throttle_and_pre_session_constraints(auth_session: Session) -> None:
    now = datetime.now(UTC)
    rows = [
        AuthThrottle(
            scope_type="other",
            scope_key_hash=b"x" * 32,
            failure_count=0,
            window_started_at=now,
            expires_at=now + timedelta(hours=1),
        ),
        AuthThrottle(
            scope_type="ip",
            scope_key_hash=b"x" * 32,
            failure_count=-1,
            window_started_at=now,
            expires_at=now + timedelta(hours=1),
        ),
        AuthPreSession(
            token_hash=b"x" * 32,
            csrf_token_hash=b"y" * 32,
            ip_key=b"z" * 32,
            created_at=now,
            expires_at=now,
        ),
    ]
    for item in rows:
        with auth_session.begin_nested() as savepoint:
            auth_session.add(item)
            with pytest.raises(DBAPIError):
                auth_session.flush()
            savepoint.rollback()


@pytest.mark.parametrize(
    "assignment",
    [
        "role='invalid'",
        "password_scheme='plaintext'",
        "must_change_password=true",
        "temporary_password_expires_at=password_changed_at",
    ],
)
def test_user_constraints(auth_session: Session, assignment: str) -> None:
    user = add_user(auth_session)
    with auth_session.begin_nested() as savepoint:
        with pytest.raises(DBAPIError):
            auth_session.execute(
                text(f"UPDATE users SET {assignment} WHERE id=:id"), {"id": user.id}
            )
        savepoint.rollback()


@pytest.mark.parametrize(
    "field,value",
    [
        ("action", "invalid"),
        ("outcome", "invalid"),
        ("object_type", "invalid"),
        ("user_agent", "x" * 257),
        ("actor_user_id", uuid4()),
        ("details", []),
        ("details", {"origin": "x" * 4096}),
    ],
)
def test_audit_database_constraints(auth_session: Session, field: str, value: object) -> None:
    with auth_session.begin_nested() as savepoint:
        event = AuditEvent(action="account.created", object_type="user", outcome="success")
        setattr(event, field, value)
        auth_session.add(event)
        with pytest.raises(DBAPIError):
            auth_session.flush()
        savepoint.rollback()
