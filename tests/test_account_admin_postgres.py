"""Транзакции настоящего CLI-сервиса на PostgreSQL; без stdout с секретами."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import AuthSettings
from app.models import AuditEvent, User, UserRole, UserSession
from app.services.account_admin import AccountAdminError, AccountAdminService
from app.services.passwords import PasswordService
from tests.test_auth_schema_postgres import auth_connection as auth_connection
from tests.test_auth_schema_postgres import auth_session as auth_session
from tests.test_auth_schema_postgres import session_row

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


@pytest.fixture
def service(auth_connection) -> AccountAdminService:
    def factory() -> Session:
        return Session(bind=auth_connection, join_transaction_mode="create_savepoint")

    return AccountAdminService(factory, PasswordService(AuthSettings(hashing_profile="test")))


def test_bootstrap_duplicate_login_and_additional_admin(
    service: AccountAdminService, auth_session: Session
) -> None:
    password = "synthetic phrase test bootstrap"
    first = service.create("Synthetic.Admin", password, bootstrap=True)
    assert auth_session.get(User, first).login == "synthetic.admin"
    assert auth_session.get(User, first).role == UserRole.ADMIN
    assert not auth_session.get(User, first).must_change_password
    with pytest.raises(AccountAdminError, match="уже существует"):
        service.create("another.admin", password, bootstrap=True)
    service.create("another.admin", password, bootstrap=True, allow_existing_admin=True)
    with pytest.raises(AccountAdminError, match="логин"):
        service.create("SYNTHETIC.ADMIN", password)
    assert auth_session.scalar(select(func.count()).select_from(User)) == 2
    outcomes = auth_session.scalars(select(AuditEvent.outcome)).all()
    assert sorted(outcomes) == ["failure", "failure", "success", "success"]


def test_create_deactivate_activate_reset_and_revoke(
    service: AccountAdminService, auth_session: Session
) -> None:
    password = "synthetic phrase for creating"
    identifier = service.create("synthetic.user", password)
    user = auth_session.get(User, identifier)
    assert user.must_change_password and user.temporary_password_expires_at is not None
    assert service.passwords.verify_and_rehash(password, user.password_hash).verified
    session = session_row(user)
    auth_session.add(session)
    auth_session.commit()
    service.set_active(identifier, active=False)
    auth_session.expire_all()
    assert not auth_session.get(User, identifier).is_active
    assert auth_session.get(UserSession, session.id).revoked_at is not None
    service.set_active(identifier, active=True)
    auth_session.expire_all()
    assert auth_session.get(User, identifier).is_active
    second_session = session_row(user)
    second_session.token_hash = b"r" * 32
    auth_session.add(second_session)
    auth_session.commit()
    replacement = service.passwords.generate_temporary_password()
    service.reset_password(identifier, replacement)
    auth_session.expire_all()
    loaded = auth_session.get(User, identifier)
    assert loaded.must_change_password
    assert service.passwords.verify_and_rehash(replacement, loaded.password_hash).verified
    assert not service.passwords.verify_and_rehash(password, loaded.password_hash).verified
    assert auth_session.get(UserSession, second_session.id).revoked_at is not None
    events = auth_session.scalars(select(AuditEvent)).all()
    assert len(events) == 4
    assert all(event.actor_user_id is None and event.details["origin"] == "cli" for event in events)
    assert all("password_hash" not in event.details for event in events)


def test_last_active_admin_and_failed_operations_are_audited(
    service: AccountAdminService, auth_session: Session
) -> None:
    identifier = service.create("synthetic.admin", "synthetic phrase test admin", bootstrap=True)
    with pytest.raises(AccountAdminError, match="последнего"):
        service.set_active(identifier, active=False)
    assert auth_session.get(User, identifier).is_active
    with pytest.raises(AccountAdminError, match="не найдена"):
        service.reset_password(uuid4(), "synthetic phrase test reset")
    assert (
        auth_session.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.outcome == "failure")
        )
        == 2
    )


def test_audit_failure_rolls_back_account_change(
    service: AccountAdminService, auth_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("synthetic unavailable audit")

    monkeypatch.setattr("app.services.account_admin.write_cli_event", unavailable)
    with pytest.raises(AccountAdminError, match="аудит"):
        service.create("synthetic.rollback", "synthetic phrase test rollback")
    assert auth_session.scalar(select(func.count()).select_from(User)) == 0


def test_activation_does_not_reset_ip_throttles(
    service: AccountAdminService, auth_session: Session
) -> None:
    identifier = service.create("synthetic.user", "synthetic phrase test throttles")
    auth_session.execute(
        text(
            "INSERT INTO auth_throttles (scope_type, scope_key_hash, failure_count, "
            "window_started_at, expires_at) VALUES ('ip', decode(repeat('ab',32),'hex'), "
            "3, now(), now()+interval '1 hour')"
        )
    )
    auth_session.commit()
    service.set_active(identifier, active=True)
    assert auth_session.scalar(text("SELECT failure_count FROM auth_throttles")) == 3
