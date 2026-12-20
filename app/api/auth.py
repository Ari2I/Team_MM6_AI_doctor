"""HTTP-контур локальных аккаунтов. Маршруты активны только в AUTH_MODE=accounts."""

from __future__ import annotations

from collections.abc import Callable, Generator
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import AuthSettings, get_auth_settings
from app.models import User, UserRole, UserSession
from app.services.audit import write_auth_event
from app.services.auth import (
    AuthService,
    AuthServiceError,
    normalize_ip,
    public_user,
    safe_user_agent,
)
from app.services.passwords import PasswordListUnavailable, PasswordService


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


def auth_error(error: AuthServiceError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={
            "errors": [
                {
                    "level": "critical",
                    "code": error.code,
                    "message": str(error),
                    "row": None,
                    "column": None,
                }
            ]
        },
    )


async def auth_service_error_handler(request: Request, error: AuthServiceError) -> JSONResponse:
    return auth_error(error)


def _auth_mode_dependency(
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    _mode_or_404(settings)


router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(_auth_mode_dependency)])


@lru_cache(maxsize=1)
def _cached_service() -> AuthService:
    settings = get_auth_settings()
    return AuthService(settings, PasswordService(settings))


def _service(settings: AuthSettings) -> AuthService:
    if settings is get_auth_settings():
        return _cached_service()
    return AuthService(settings, PasswordService(settings))


def get_db() -> Generator[Session, None, None]:
    from app.db.session import SessionLocal

    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


DB = Annotated[Session, Depends(get_db)]


def _mode_or_404(settings: AuthSettings) -> None:
    if settings.mode != "accounts":
        raise AuthServiceError("not_found", "Запрошенный ресурс не найден.", 404)


def _request_ip(request: Request) -> str:
    return normalize_ip(request.client.host if request.client else None)


def _request_agent(request: Request, settings: AuthSettings) -> str:
    return safe_user_agent(request.headers.get("user-agent"), settings.audit_user_agent_max_length)


def _check_origin(request: Request, settings: AuthSettings) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        referer = request.headers.get("referer")
        if referer:
            from urllib.parse import urlsplit

            parsed = urlsplit(referer)
            origin = (
                f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else None
            )
    if origin not in settings.trusted_origins:
        raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)


def _cookie(
    response: Response, settings: AuthSettings, token: str, *, max_age: int | None = None
) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        path=settings.cookie_path,
    )


def _clear_cookie(response: Response, settings: AuthSettings) -> None:
    response.delete_cookie(
        settings.session_cookie_name,
        path=settings.cookie_path,
        secure=settings.cookie_secure,
        httponly=True,
        samesite=settings.cookie_samesite,
    )


def _auth_context(
    session: Session, settings: AuthSettings, request: Request, raw_cookie: str | None
) -> tuple[AuthService, User, UserSession]:
    service = _service(settings)
    user, item = service.current_session(
        session, raw_cookie, ip=_request_ip(request), agent=_request_agent(request, settings)
    )
    return service, user, item


def get_current_user(
    request: Request,
    session: DB,
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> User:
    _mode_or_404(settings)
    try:
        _, user, _ = _auth_context(
            session, settings, request, request.cookies.get(settings.session_cookie_name)
        )
        return user
    except AuthServiceError:
        session.commit()
        raise


def get_current_context(
    request: Request,
    session: DB,
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> tuple[AuthService, User, UserSession]:
    _mode_or_404(settings)
    try:
        return _auth_context(
            session, settings, request, request.cookies.get(settings.session_cookie_name)
        )
    except AuthServiceError:
        session.commit()
        raise


def require_role(role: UserRole) -> Callable[..., User]:
    def dependency(user: Annotated[User, Depends(get_current_user)]) -> User:
        if user.role != role:
            raise AuthServiceError("forbidden", "Недостаточно прав.", 403)
        return user

    return dependency


def require_password_change_completed(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    if user.must_change_password:
        raise AuthServiceError("must_change_password", "Сначала смените временный пароль.", 403)
    return user


def _application_session() -> Generator[Session | None, None, None]:
    if get_auth_settings().mode == "basic":
        yield None
        return
    yield from get_db()


def application_user(
    request: Request,
    session: Annotated[Session | None, Depends(_application_session)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> User | None:
    """Auth dependency usable by application routes without changing basic mode."""
    if settings.mode == "basic":
        return None
    assert session is not None
    try:
        _, user, _ = _auth_context(
            session, settings, request, request.cookies.get(settings.session_cookie_name)
        )
        if user.must_change_password:
            raise AuthServiceError("must_change_password", "Сначала смените временный пароль.", 403)
        return user
    except AuthServiceError:
        session.commit()
        raise
    finally:
        # Application routes use their own transaction. Release the row lock from
        # current_session before an upload can insert applications.created_by.
        session.close()


def application_secretary(
    user: Annotated[User | None, Depends(application_user)],
) -> User | None:
    if user is not None and user.role != UserRole.SECRETARY:
        raise AuthServiceError("forbidden", "Недостаточно прав.", 403)
    return user


@router.get("/csrf", response_model=None)
def csrf(
    request: Request,
    response: Response,
    session: DB,
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> dict[str, str] | JSONResponse:
    _mode_or_404(settings)
    service = _service(settings)
    ip = _request_ip(request)
    if request.cookies.get(settings.session_cookie_name):
        try:
            _, item = service.current_session(
                session,
                request.cookies.get(settings.session_cookie_name),
                ip=ip,
                agent=_request_agent(request, settings),
            )
            csrf_token = service.rotate_csrf(session, item)
            response.headers["Cache-Control"] = "no-store"
            return {"csrf_token": csrf_token}
        except AuthServiceError:
            session.commit()
    try:
        token, csrf_token = service.create_pre_session(session, ip)
        session.commit()
    except AuthServiceError as error:
        session.commit()
        return auth_error(error)
    response.set_cookie(
        "vrach-pre-session",
        token,
        max_age=settings.pre_session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        path="/auth",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"csrf_token": csrf_token}


@router.post("/login", response_model=None)
def login(
    request: Request,
    response: Response,
    payload: LoginRequest,
    session: DB,
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> dict[str, object] | JSONResponse:
    _mode_or_404(settings)
    service = _service(settings)
    try:
        _check_origin(request, settings)
        user, token, new_csrf = service.login(
            session,
            payload.login,
            payload.password,
            pre_token=request.cookies.get("vrach-pre-session"),
            csrf=csrf_token,
            ip=_request_ip(request),
            agent=_request_agent(request, settings),
        )
        response.delete_cookie(
            "vrach-pre-session",
            path="/auth",
            secure=settings.cookie_secure,
            httponly=True,
            samesite=settings.cookie_samesite,
        )
        _cookie(response, settings, token)
        response.headers["Cache-Control"] = "no-store"
        return {"user": public_user(user), "csrf_token": new_csrf}
    except AuthServiceError as error:
        if error.code == "csrf_failed":
            write_auth_event(
                session,
                "csrf.rejected",
                "denied",
                object_type="route",
                ip_address=_request_ip(request),
                user_agent=_request_agent(request, settings),
            )
        session.commit()
        return auth_error(error)
    except SQLAlchemyError:
        session.rollback()
        return auth_error(
            AuthServiceError(
                "auth_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
            )
        )


@router.get("/me")
def me(
    response: Response,
    session: DB,
    context: Annotated[tuple[AuthService, User, UserSession], Depends(get_current_context)],
) -> dict[str, object]:
    service, user, item = context
    csrf_token = service.rotate_csrf(session, item)
    response.headers["Cache-Control"] = "no-store"
    return {"user": public_user(user), "csrf_token": csrf_token}


@router.post("/logout", response_model=None)
def logout(
    request: Request,
    response: Response,
    session: DB,
    context: Annotated[tuple[AuthService, User, UserSession], Depends(get_current_context)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> Response | JSONResponse:
    service, user, item = context
    try:
        _check_origin(request, settings)
        if not service.csrf_valid(item, csrf_token):
            raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)
        service.logout(session, item, user, _request_ip(request), _request_agent(request, settings))
        _clear_cookie(response, settings)
        response.status_code = 204
        return response
    except AuthServiceError as error:
        if error.code == "csrf_failed":
            write_auth_event(
                session,
                "csrf.rejected",
                "denied",
                actor_user_id=user.id,
                object_type="route",
                ip_address=_request_ip(request),
                user_agent=_request_agent(request, settings),
            )
        session.commit()
        return auth_error(error)
    except SQLAlchemyError:
        session.rollback()
        return auth_error(
            AuthServiceError(
                "auth_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
            )
        )


@router.post("/password/change", response_model=None)
def change_password(
    request: Request,
    response: Response,
    payload: ChangePasswordRequest,
    session: DB,
    context: Annotated[tuple[AuthService, User, UserSession], Depends(get_current_context)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> dict[str, object] | JSONResponse:
    service, user, item = context
    try:
        _check_origin(request, settings)
        if not service.csrf_valid(item, csrf_token):
            raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)
        token, new_csrf = service.change_password(
            session,
            user,
            payload.current_password,
            payload.new_password,
            item,
            _request_ip(request),
            _request_agent(request, settings),
        )
        _cookie(response, settings, token)
        response.headers["Cache-Control"] = "no-store"
        return {"user": public_user(user), "csrf_token": new_csrf}
    except AuthServiceError as error:
        if error.code == "csrf_failed":
            write_auth_event(
                session,
                "csrf.rejected",
                "denied",
                actor_user_id=user.id,
                object_type="route",
                ip_address=_request_ip(request),
                user_agent=_request_agent(request, settings),
            )
        session.commit()
        return auth_error(error)
    except PasswordListUnavailable:
        session.rollback()
        return auth_error(
            AuthServiceError(
                "auth_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
            )
        )
    except SQLAlchemyError:
        session.rollback()
        return auth_error(
            AuthServiceError(
                "auth_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
            )
        )
