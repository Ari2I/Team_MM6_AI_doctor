"""HTTP-контракт A2 без базы данных и секретов."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_auth_settings, get_current_context, get_db
from app.config import AuthSettings
from app.main import create_app
from app.models import UserRole
from app.services.auth import AuthServiceError, public_user, token_bytes, token_hash, token_text


class FakeSession:
    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass

    def execute(self, statement: object) -> None:
        pass


class FakeAuthService:
    def __init__(self, *, valid_csrf: bool = True) -> None:
        self.valid_csrf = valid_csrf

    def login(self, session: object, *args: object, **kwargs: object) -> tuple[object, str, str]:
        if not kwargs.get("csrf") or not kwargs.get("pre_token"):
            raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)
        return (
            SimpleNamespace(
                id=uuid4(),
                login="synthetic.user",
                role=UserRole.SECRETARY,
                is_active=True,
                must_change_password=False,
            ),
            token_text(b"t" * 32),
            token_text(b"c" * 32),
        )

    def csrf_valid(self, item: object, token: str | None) -> bool:
        return self.valid_csrf

    def logout(self, *args: object, **kwargs: object) -> None:
        pass

    def rotate_csrf(self, session: object, item: object) -> str:
        return token_text(b"r" * 32)


def account_settings() -> AuthSettings:
    return AuthSettings(
        mode="accounts",
        login_key_hash_secret="x" * 32,
        trusted_origins=("http://testserver",),
        cookie_secure=False,
        dev_allow_insecure_cookie=True,
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    import app.api.auth as auth_api

    monkeypatch.setattr(auth_api, "_service", lambda settings: FakeAuthService())
    application = create_app()
    application.dependency_overrides[get_auth_settings] = account_settings
    application.dependency_overrides[get_db] = lambda: FakeSession()
    with TestClient(application) as test_client:
        yield test_client


def test_basic_mode_hides_auth_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    application = create_app()
    application.dependency_overrides[get_auth_settings] = lambda: AuthSettings(mode="basic")
    application.dependency_overrides[get_db] = lambda: FakeSession()
    with TestClient(application) as client:
        result = client.get("/auth/csrf")
        malformed = client.post("/auth/login", json={})
    assert result.status_code == 404
    assert result.json()["errors"][0]["code"] == "not_found"
    assert malformed.status_code == 404


def test_login_cookie_flags_and_safe_response(client: TestClient) -> None:
    result = client.post(
        "/auth/login",
        json={"login": "synthetic.user", "password": "synthetic password"},
        headers={"X-CSRF-Token": token_text(b"c" * 32), "Origin": "http://testserver"},
        cookies={"vrach-pre-session": token_text(b"p" * 32)},
    )
    assert result.status_code == 200
    body = result.json()
    assert set(body["user"]) == {"id", "login", "role", "is_active", "must_change_password"}
    assert (
        "password_hash" not in result.text
        and "token_hash" not in result.text
        and "synthetic password" not in result.text
    )
    cookie = result.headers["set-cookie"].lower()
    assert "vrach-session=" in cookie
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert "secure" not in cookie


def test_login_missing_csrf_uses_error_envelope(client: TestClient) -> None:
    result = client.post("/auth/login", json={"login": "synthetic", "password": "synthetic"})
    assert result.status_code == 403
    assert result.json() == {
        "errors": [
            {
                "level": "critical",
                "code": "csrf_failed",
                "message": "Обновите страницу и повторите действие.",
                "row": None,
                "column": None,
            }
        ]
    }


def test_logout_requires_origin_and_csrf(monkeypatch: pytest.MonkeyPatch) -> None:
    user = SimpleNamespace(
        id=uuid4(),
        login="synthetic",
        role=UserRole.SECRETARY,
        is_active=True,
        must_change_password=False,
    )
    item = SimpleNamespace(id=uuid4())
    application = create_app()
    application.dependency_overrides[get_auth_settings] = account_settings
    application.dependency_overrides[get_db] = lambda: FakeSession()
    application.dependency_overrides[get_current_context] = lambda: (FakeAuthService(), user, item)
    with TestClient(application) as client:
        result = client.post("/auth/logout", headers={"X-CSRF-Token": "bad"})
    assert result.status_code == 403
    assert result.json()["errors"][0]["code"] == "csrf_failed"


def test_logout_success_clears_session_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    user = SimpleNamespace(
        id=uuid4(),
        login="synthetic",
        role=UserRole.SECRETARY,
        is_active=True,
        must_change_password=False,
    )
    item = SimpleNamespace(id=uuid4())
    application = create_app()
    application.dependency_overrides[get_auth_settings] = account_settings
    application.dependency_overrides[get_db] = lambda: FakeSession()
    application.dependency_overrides[get_current_context] = lambda: (FakeAuthService(), user, item)
    with TestClient(application) as client:
        result = client.post(
            "/auth/logout",
            headers={"X-CSRF-Token": token_text(b"c" * 32), "Origin": "http://testserver"},
        )
    assert result.status_code == 204
    assert "vrach-session=" in result.headers.get("set-cookie", "")


def test_public_user_and_token_helpers_do_not_expose_secrets() -> None:
    user = SimpleNamespace(
        id=uuid4(),
        login="synthetic",
        role=UserRole.ADMIN,
        is_active=True,
        must_change_password=True,
        password_hash="hidden",
    )
    result = public_user(user)
    assert "password_hash" not in result and result["must_change_password"] is True
    raw = b"x" * 32
    assert token_bytes(token_text(raw)) == raw
    assert token_hash(raw) != raw
    assert token_bytes("bad.token") is None


def test_must_change_dependency_rejects_until_password_changed() -> None:
    from app.api.auth import require_password_change_completed

    user = SimpleNamespace(must_change_password=True)
    with pytest.raises(AuthServiceError) as error:
        require_password_change_completed(user)
    assert error.value.code == "must_change_password"
