"""A2 AuthService на настоящем PostgreSQL без вывода секретов."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import AuthSettings
from app.models import AuditEvent, User, UserRole, UserSession
from app.services.auth import AuthService, AuthServiceError, token_bytes
from app.services.passwords import PasswordService
from tests.test_auth_schema_postgres import auth_session as auth_session

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


@pytest.fixture
def auth_service() -> AuthService:
    settings = AuthSettings(
        hashing_profile="test",
        login_key_hash_secret="synthetic-login-key-32-bytes-minimum",
        cookie_secure=False,
        dev_allow_insecure_cookie=True,
    )
    return AuthService(settings, PasswordService(settings), key=b"k" * 32)


def add_real_user(session: Session, service: AuthService, *, must_change: bool = False) -> User:
    now = service._now()
    user = User(
        login="synthetic.user",
        role=UserRole.SECRETARY,
        password_hash=service.passwords.hash_password("Synthetic password for A2"),
        must_change_password=must_change,
        password_changed_at=now,
        temporary_password_expires_at=now + timedelta(days=1) if must_change else None,
    )
    session.add(user)
    session.flush()
    return user


def pre_login(session: Session, service: AuthService) -> tuple[str, str]:
    return service.create_pre_session(session, "127.0.0.1")


def test_login_stores_only_hash_and_returns_new_token(
    auth_session: Session, auth_service: AuthService
) -> None:
    user = add_real_user(auth_session, auth_service)
    pre, csrf = pre_login(auth_session, auth_service)
    loaded, token, response_csrf = auth_service.login(
        auth_session,
        "SYNTHETIC.USER",
        "Synthetic password for A2",
        pre_token=pre,
        csrf=csrf,
        ip="127.0.0.1",
        agent="synthetic-agent",
    )
    assert loaded.id == user.id
    assert token_bytes(token) is not None and len(token_bytes(token) or b"") == 32
    assert token != pre and response_csrf != csrf
    stored = auth_session.scalar(select(UserSession).where(UserSession.user_id == user.id))
    assert stored is not None and stored.token_hash != token.encode()
    assert auth_session.scalar(
        select(AuditEvent.action).where(AuditEvent.action == "login.success")
    )


def test_unknown_and_wrong_password_have_same_public_error_and_lock_expires(
    auth_session: Session, auth_service: AuthService
) -> None:
    add_real_user(auth_session, auth_service)
    for login, password in [
        ("unknown.user", "wrong password for A2"),
        ("synthetic.user", "wrong password for A2"),
    ]:
        pre, csrf = pre_login(auth_session, auth_service)
        with pytest.raises(AuthServiceError) as error:
            auth_service.login(
                auth_session,
                login,
                password,
                pre_token=pre,
                csrf=csrf,
                ip="127.0.0.1",
                agent="synthetic-agent",
            )
        assert error.value.code == "invalid_credentials"
    for _ in range(auth_service.settings.login_account_max_attempts - 2):
        pre, csrf = pre_login(auth_session, auth_service)
        with pytest.raises(AuthServiceError) as error:
            auth_service.login(
                auth_session,
                "synthetic.user",
                "wrong password for A2",
                pre_token=pre,
                csrf=csrf,
                ip="127.0.0.1",
                agent="synthetic-agent",
            )
        assert error.value.code == "invalid_credentials"
    pre, csrf = pre_login(auth_session, auth_service)
    with pytest.raises(AuthServiceError) as error:
        auth_service.login(
            auth_session,
            "synthetic.user",
            "Synthetic password for A2",
            pre_token=pre,
            csrf=csrf,
            ip="127.0.0.1",
            agent="synthetic-agent",
        )
    assert error.value.code == "invalid_credentials"
    auth_service._now = lambda: (
        datetime.now(UTC) + timedelta(seconds=auth_service.settings.login_lock_seconds + 1)
    )
    pre, csrf = pre_login(auth_session, auth_service)
    user, _, _ = auth_service.login(
        auth_session,
        "synthetic.user",
        "Synthetic password for A2",
        pre_token=pre,
        csrf=csrf,
        ip="127.0.0.1",
        agent="synthetic-agent",
    )
    assert user.login == "synthetic.user"


def test_expired_and_logout_sessions_are_rejected(
    auth_session: Session, auth_service: AuthService
) -> None:
    add_real_user(auth_session, auth_service)
    pre, csrf = pre_login(auth_session, auth_service)
    user, token, _ = auth_service.login(
        auth_session,
        "synthetic.user",
        "Synthetic password for A2",
        pre_token=pre,
        csrf=csrf,
        ip="127.0.0.1",
        agent="agent",
    )
    _, item = auth_service.current_session(auth_session, token, ip="127.0.0.1", agent="agent")
    auth_service.logout(auth_session, item, user, "127.0.0.1", "agent")
    with pytest.raises(AuthServiceError) as error:
        auth_service.current_session(auth_session, token, ip="127.0.0.1", agent="agent")
    assert error.value.code == "unauthorized"

    pre, csrf = pre_login(auth_session, auth_service)
    _, token, _ = auth_service.login(
        auth_session,
        "synthetic.user",
        "Synthetic password for A2",
        pre_token=pre,
        csrf=csrf,
        ip="127.0.0.1",
        agent="agent",
    )
    auth_service._now = lambda: (
        datetime.now(UTC) + timedelta(seconds=auth_service.settings.session_idle_seconds + 1)
    )
    with pytest.raises(AuthServiceError):
        auth_service.current_session(auth_session, token, ip="127.0.0.1", agent="agent")


def test_csrf_rotation_and_password_change_revoke_other_sessions(
    auth_session: Session, auth_service: AuthService
) -> None:
    user = add_real_user(auth_session, auth_service, must_change=True)
    pre, csrf = pre_login(auth_session, auth_service)
    _, first_token, _ = auth_service.login(
        auth_session,
        "synthetic.user",
        "Synthetic password for A2",
        pre_token=pre,
        csrf=csrf,
        ip="127.0.0.1",
        agent="agent",
    )
    _, first_item = auth_service.current_session(
        auth_session, first_token, ip="127.0.0.1", agent="agent"
    )
    old_csrf = token_bytes(csrf)
    assert old_csrf is not None
    rotated = auth_service.rotate_csrf(auth_session, first_item)
    assert rotated != csrf and auth_service.csrf_valid(first_item, rotated)
    assert not auth_service.csrf_valid(first_item, csrf)

    pre, csrf = pre_login(auth_session, auth_service)
    _, second_token, _ = auth_service.login(
        auth_session,
        "synthetic.user",
        "Synthetic password for A2",
        pre_token=pre,
        csrf=csrf,
        ip="127.0.0.1",
        agent="agent",
    )
    _, second_item = auth_service.current_session(
        auth_session, second_token, ip="127.0.0.1", agent="agent"
    )
    new_token, new_csrf = auth_service.change_password(
        auth_session,
        user,
        "Synthetic password for A2",
        "A new synthetic password for A2",
        second_item,
        "127.0.0.1",
        "agent",
    )
    assert user.must_change_password is False
    assert new_token != second_token and new_csrf
    assert auth_session.get(UserSession, first_item.id).revoked_at is not None
    assert auth_session.get(UserSession, second_item.id).revoked_at is not None
