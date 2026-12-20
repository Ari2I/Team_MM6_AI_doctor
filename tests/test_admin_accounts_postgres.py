"""A4 PostgreSQL-проверки admin-операций и безопасного reader-аудита."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import AuthSettings
from app.models import AuditEvent, User, UserRole, UserSession
from app.services.admin_accounts import AdminAccountError, AdminAccountService
from app.services.audit_reader import audit_query, encode_audit_cursor
from app.services.passwords import PasswordService
from tests.test_auth_schema_postgres import auth_session as auth_session

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


@pytest.fixture
def service() -> AdminAccountService:
    settings = AuthSettings(hashing_profile="test")
    return AdminAccountService(settings, PasswordService(settings))


def admin(session: Session) -> User:
    user = User(
        login="a4.admin",
        role=UserRole.ADMIN,
        password_hash="synthetic",
        password_changed_at=datetime.now(UTC),
    )
    session.add(user)
    session.flush()
    return user


def test_admin_actions_are_atomic_and_audited(
    auth_session: Session, service: AdminAccountService
) -> None:
    actor = admin(auth_session)
    created = service.create(
        auth_session,
        actor.id,
        "A4.Secretary",
        UserRole.SECRETARY,
        "synthetic temporary password",
    )
    service.patch(auth_session, actor.id, created.id, is_active=False, role=None)
    service.patch(auth_session, actor.id, created.id, is_active=True, role=UserRole.SECRETARY)
    service.reset_password(auth_session, actor.id, created.id, "synthetic replacement password")
    auth_session.commit()
    actions = auth_session.scalars(select(AuditEvent.action)).all()
    assert actions.count("account.created") == 1
    assert actions.count("account.disabled") == 1
    assert actions.count("account.unlocked") == 1
    assert actions.count("account.role_changed") == 0
    assert actions.count("password.reset_completed") == 1
    assert actions.count("account.sessions_revoked") == 1
    assert auth_session.get(User, created.id).must_change_password


def test_last_admin_cannot_be_disabled_or_downgraded(
    auth_session: Session, service: AdminAccountService
) -> None:
    actor = admin(auth_session)
    with pytest.raises(AdminAccountError, match="последнего"):
        service.patch(auth_session, actor.id, actor.id, is_active=False, role=None)
    with pytest.raises(AdminAccountError, match="последнего"):
        service.patch(auth_session, actor.id, actor.id, is_active=None, role=UserRole.SECRETARY)
    assert auth_session.get(User, actor.id).is_active
    assert auth_session.get(User, actor.id).role == UserRole.ADMIN


def test_reader_filters_paginates_and_hides_application_details(auth_session: Session) -> None:
    actor = admin(auth_session)
    for _ in range(3):
        auth_session.add(
            AuditEvent(
                actor_user_id=actor.id,
                action="application.viewed",
                object_type="application",
                object_id=uuid4(),
                outcome="success",
                user_agent="CANARY\nagent",
                details={"schema_version": "application.1", "diagnosis": "CANARY"},
            )
        )
    auth_session.flush()
    rows = audit_query(auth_session, action="application.viewed", limit=2)
    assert len(rows) == 3
    cursor = encode_audit_cursor(rows[1].occurred_at, rows[1].id)
    page = audit_query(auth_session, action="application.viewed", cursor=cursor, limit=2)
    assert len(page) == 1
    assert page[0].details["diagnosis"] == "CANARY"


def test_reset_revokes_sessions(auth_session: Session, service: AdminAccountService) -> None:
    actor = admin(auth_session)
    user = service.create(
        auth_session, actor.id, "a4.session", UserRole.SECRETARY, "synthetic session password"
    )
    now = datetime.now(UTC)
    auth_session.add(
        UserSession(
            user_id=user.id,
            token_hash=b"x" * 32,
            csrf_token_hash=b"y" * 32,
            created_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(hours=1),
            absolute_expires_at=now + timedelta(hours=2),
            created_ip="127.0.0.1",
            user_agent="synthetic",
        )
    )
    auth_session.flush()
    service.reset_password(auth_session, actor.id, user.id, "synthetic reset password")
    assert (
        auth_session.scalar(
            select(func.count()).select_from(UserSession).where(UserSession.revoked_at.is_not(None))
        )
        == 1
    )
