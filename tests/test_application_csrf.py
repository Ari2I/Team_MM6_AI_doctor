"""Защита загрузки до чтения multipart и проверка на реальной сессии PostgreSQL."""

import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import Request

from app.api import auth
from app.api.applications import get_session
from app.config import AuthSettings, get_auth_settings
from app.main import create_app
from app.models import Application, AuditEvent, User, UserRole, UserSession
from app.scripts.import_reference import import_reference, read_reference
from app.services.auth import AuthService, token_hash, token_text
from app.services.passwords import PasswordService

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://testserver"
TOKEN = token_text(b"a" * 32)
FILES = {"file": ("synthetic.xlsx", (ROOT / "tests/data/sample_ok.xlsx").read_bytes())}


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch) -> Iterator[AuthSettings]:
    monkeypatch.setenv("AUTH_MODE", "accounts")
    monkeypatch.setenv("AUTH_TRUSTED_ORIGINS", '["http://testserver"]')
    monkeypatch.setenv("AUTH_LOGIN_KEY_HASH_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_DEV_ALLOW_INSECURE_COOKIE", "true")
    auth._cached_service.cache_clear()
    get_auth_settings.cache_clear()
    try:
        yield get_auth_settings()
    finally:
        auth._cached_service.cache_clear()
        get_auth_settings.cache_clear()


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch, accounts: AuthSettings) -> Mock:
    database = Mock(spec=Session)
    service = AuthService(accounts, PasswordService(accounts))
    user = User(id=uuid4(), role=UserRole.SECRETARY, must_change_password=False)
    item = UserSession(id=uuid4(), csrf_token_hash=token_hash(b"a" * 32))

    def db() -> Iterator[Session]:
        yield database

    monkeypatch.setattr(auth, "get_db", db)
    monkeypatch.setattr(auth, "_auth_context", lambda *args: (service, user, item))
    return database


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": ORIGIN},
        {"Origin": ORIGIN, "X-CSRF-Token": "invalid"},
        {"Origin": ORIGIN, "X-CSRF-Token": token_text(b"b" * 32)},
        {"X-CSRF-Token": TOKEN},
        {"Origin": "null", "Referer": ORIGIN + "/", "X-CSRF-Token": TOKEN},
        {"Origin": ORIGIN + ":8080", "X-CSRF-Token": TOKEN},
        {"Referer": "https://other.example/", "X-CSRF-Token": TOKEN},
    ],
)
def test_upload_rejected_before_multipart(
    headers: dict[str, str], session: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Request, "stream", lambda *_: pytest.fail("Прочитано тело запроса"))
    with TestClient(create_app()) as client:
        response = client.post("/applications", files=FILES, headers=headers)
    assert response.status_code == 403
    assert response.json()["errors"][0]["code"] == "csrf_failed"
    session.execute.assert_called_once()
    session.commit.assert_called_once()


@pytest.mark.parametrize("source", [{"Origin": ORIGIN}, {"Referer": ORIGIN + "/page"}])
def test_valid_csrf_reaches_file_validation(source: dict[str, str], session: Mock) -> None:
    app = create_app()
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as client:
        response = client.post(
            "/applications",
            files={"file": ("invalid.txt", b"test")},
            headers={**source, "X-CSRF-Token": TOKEN},
        )
    assert response.status_code == 422
    session.execute.assert_not_called()


@pytest.mark.parametrize(
    ("role", "must_change", "code"),
    [(UserRole.ADMIN, False, "forbidden"), (UserRole.SECRETARY, True, "must_change_password")],
)
def test_role_and_temporary_password_checked_before_csrf(
    role: UserRole, must_change: bool, code: str, session: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = User(id=uuid4(), role=role, must_change_password=must_change)
    monkeypatch.setattr(auth, "_auth_context", lambda *args: (Mock(), user, Mock()))
    with TestClient(create_app()) as client:
        response = client.post("/applications", files=FILES)
    assert response.status_code == 403
    assert response.json()["errors"][0]["code"] == code
    session.execute.assert_not_called()


def test_csrf_audit_unavailable_fails_closed(session: Mock) -> None:
    session.execute.side_effect = SQLAlchemyError("internal")
    with TestClient(create_app()) as client:
        response = client.post("/applications", files=FILES)
    assert response.status_code == 503
    assert response.json()["errors"][0]["code"] == "audit_unavailable"
    assert "internal" not in response.text


def test_basic_upload_still_reaches_validation_without_csrf() -> None:
    app = create_app()
    app.dependency_overrides[get_session] = lambda: Mock(spec=Session)
    with TestClient(app) as client:
        response = client.post("/applications", files={"file": ("invalid.txt", b"test")})
    assert response.status_code == 422


@pytest.mark.skipif(os.getenv("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL")
def test_upload_with_rotated_csrf_and_audit(
    accounts: AuthSettings, shared_auth_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db import session as db

    factory = sessionmaker(
        bind=shared_auth_session.get_bind(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    monkeypatch.setattr(db, "SessionLocal", factory)
    password = "Synthetic upload test password"
    user = User(
        login="test.secretary",
        role=UserRole.SECRETARY,
        password_hash=PasswordService(accounts).hash_password(password),
        must_change_password=False,
    )
    shared_auth_session.add(user)
    import_reference(
        shared_auth_session, read_reference(ROOT / "data/reference/demo-v2.json"), True
    )
    with TestClient(create_app()) as client:
        assert client.post("/applications", files=FILES).status_code == 401
        pre = client.get("/auth/csrf").json()["csrf_token"]
        login = client.post(
            "/auth/login",
            json={"login": user.login, "password": password},
            headers={"Origin": ORIGIN, "X-CSRF-Token": pre},
        )
        assert login.status_code == 200
        old = login.json()["csrf_token"]
        current = client.get("/auth/me").json()["csrf_token"]
        stale = client.post(
            "/applications", files=FILES, headers={"Origin": ORIGIN, "X-CSRF-Token": old}
        )
        assert stale.status_code == 403
        assert client.get("/applications").json() == []
        accepted = client.post(
            "/applications", files=FILES, headers={"Origin": ORIGIN, "X-CSRF-Token": current}
        )
        assert accepted.status_code == 201
        assert len(client.get("/applications").json()) == 1
    with factory() as check:
        assert check.scalars(select(Application.created_by)).one() == user.id
        denied = check.scalars(select(AuditEvent).where(AuditEvent.action == "csrf.rejected")).one()
        assert denied.actor_user_id == user.id and denied.outcome == "denied"
        assert denied.details == {"schema_version": "auth.1", "origin": "api"}
