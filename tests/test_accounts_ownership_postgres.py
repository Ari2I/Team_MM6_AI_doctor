"""Сквозная проверка accounts-доступа к карточке, AI-отчёту и Excel."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import applications, auth
from app.api.auth import get_auth_settings
from app.config import AuthSettings
from app.main import app
from app.models import User, UserRole
from app.services.ai_reports import save_ai_result
from app.services.passwords import PasswordService
from tests.ai_report_data import integration_result
from tests.test_demo_v2 import import_reference, read_reference

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://testserver"
OWNER_PASSWORD = "Synthetic owner password"
OTHER_PASSWORD = "Synthetic other password"


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch) -> AuthSettings:
    monkeypatch.setenv("AUTH_MODE", "accounts")
    monkeypatch.setenv("AUTH_TRUSTED_ORIGINS", f'["{ORIGIN}"]')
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


def _db_override(session: Session):
    def provide() -> Iterator[Session]:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise

    return provide


def _login(client: TestClient, login: str, password: str) -> str:
    csrf = client.get("/auth/csrf")
    assert csrf.status_code == 200
    response = client.post(
        "/auth/login",
        json={"login": login, "password": password},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf.json()["csrf_token"]},
    )
    assert response.status_code == 200
    return response.json()["csrf_token"]


def test_secretary_upload_and_owner_only_content_access(
    accounts: AuthSettings,
    shared_auth_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "ai/src"))
    password_service = PasswordService(accounts)
    owner = User(
        login="acceptance.owner",
        role=UserRole.SECRETARY,
        password_hash=password_service.hash_password(OWNER_PASSWORD),
        must_change_password=False,
    )
    other = User(
        login="acceptance.other",
        role=UserRole.SECRETARY,
        password_hash=password_service.hash_password(OTHER_PASSWORD),
        must_change_password=False,
    )
    shared_auth_session.add_all([owner, other])
    import_reference(
        shared_auth_session,
        read_reference(ROOT / "data/reference/demo-v2.json"),
        True,
    )
    shared_auth_session.flush()

    db = _db_override(shared_auth_session)
    original_auth_get_db = auth.get_db
    monkeypatch.setattr(auth, "get_db", db)
    monkeypatch.setattr(applications, "record_denied", lambda *args: None)
    app.dependency_overrides[original_auth_get_db] = db
    app.dependency_overrides[applications.get_session] = db
    app.dependency_overrides[get_auth_settings] = lambda: accounts
    try:
        with (
            TestClient(app) as anonymous,
            TestClient(app) as owner_client,
            TestClient(app) as other_client,
        ):
            assert (
                anonymous.post(
                    "/applications",
                    files={
                        "file": ("correct.xlsx", (ROOT / "data/demo/correct.xlsx").read_bytes())
                    },
                ).status_code
                == 401
            )

            csrf = _login(owner_client, owner.login, OWNER_PASSWORD)
            created = owner_client.post(
                "/applications",
                files={"file": ("correct.xlsx", (ROOT / "data/demo/correct.xlsx").read_bytes())},
                headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            )
            assert created.status_code == 201
            identifier = UUID(created.json()["application"]["id"])

            application = shared_auth_session.get(applications.Application, identifier)
            assert application is not None
            save_ai_result(
                shared_auth_session,
                identifier,
                integration_result(application),
                currency="RUB",
                backend_revision="a" * 40,
                ai_revision="b" * 40,
            )
            shared_auth_session.commit()

            assert owner_client.get(f"/applications/{identifier}").status_code == 200
            assert owner_client.get(f"/applications/{identifier}/ai-report").status_code == 200
            assert owner_client.get(f"/applications/{identifier}/report.xlsx").status_code == 200

            for path in (
                f"/applications/{identifier}",
                f"/applications/{identifier}/ai-report",
                f"/applications/{identifier}/report.xlsx",
            ):
                assert anonymous.get(path).status_code == 401

            _login(other_client, other.login, OTHER_PASSWORD)
            assert other_client.get("/applications").json() == []
            for path in (
                f"/applications/{identifier}",
                f"/applications/{identifier}/ai-report",
                f"/applications/{identifier}/report.xlsx",
            ):
                response = other_client.get(path)
                assert response.status_code == 404
                assert response.json()["errors"][0]["code"] == "not_found"
    finally:
        app.dependency_overrides.pop(original_auth_get_db, None)
        app.dependency_overrides.pop(applications.get_session, None)
        app.dependency_overrides.pop(get_auth_settings, None)
