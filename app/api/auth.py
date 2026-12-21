"""HTTP-контур локальных аккаунтов. Маршруты активны только в AUTH_MODE=accounts."""

from __future__ import annotations

import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import AuthSettings, get_auth_settings
from app.models import User, UserCapability, UserRole, UserSession
from app.schemas.admin_api import (
    AdminResetPassword,
    AdminUserCreate,
    AdminUserPage,
    AdminUserPatch,
    AdminUserView,
    AuditEventPage,
    AuditEventView,
    CapabilityChange,
    CapabilityView,
)
from app.services.admin_accounts import AdminAccountError, AdminAccountService
from app.services.audit import write_audit_event, write_auth_event
from app.services.audit_reader import (
    AuditCursorError,
    audit_query,
    count_recent_exports,
    decode_audit_cursor,
    encode_audit_cursor,
)
from app.services.auth import (
    AuthService,
    AuthServiceError,
    normalize_ip,
    public_user,
    safe_user_agent,
)
from app.services.capabilities import grant_capability, revoke_capability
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


def require_admin_context(
    context: Annotated[tuple[AuthService, User, UserSession], Depends(get_current_context)],
) -> tuple[AuthService, User, UserSession]:
    service, user, item = context
    if user.role != UserRole.ADMIN:
        raise AuthServiceError("forbidden", "Недостаточно прав.", 403)
    if user.must_change_password:
        raise AuthServiceError("must_change_password", "Сначала смените временный пароль.", 403)
    return service, user, item


AdminContext = Annotated[tuple[AuthService, User, UserSession], Depends(require_admin_context)]

AUDIT_READ_CAPABILITY = "audit:read"


def require_capability_context(
    context: Annotated[tuple[AuthService, User, UserSession], Depends(get_current_context)],
    capability: str = AUDIT_READ_CAPABILITY,
) -> tuple[AuthService, User, UserSession]:
    service, user, item = context
    if capability == AUDIT_READ_CAPABILITY and user.role != UserRole.ADMIN:
        raise AuthServiceError("forbidden", "Недостаточно прав.", 403)
    if user.must_change_password:
        raise AuthServiceError("must_change_password", "Сначала смените временный пароль.", 403)
    return service, user, item


AuditContext = Annotated[tuple[AuthService, User, UserSession], Depends(require_capability_context)]


def _admin_service(service: AuthService) -> AdminAccountService:
    return AdminAccountService(service.settings, service.passwords)


def _admin_error(error: AdminAccountError) -> JSONResponse:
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


def _audit_unavailable_error() -> JSONResponse:
    return auth_error(
        AuthServiceError(
            "audit_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
        )
    )


def _check_session_csrf(
    request: Request,
    service: AuthService,
    item: UserSession,
    csrf_token: str | None,
) -> None:
    _check_origin(request, service.settings)
    if not service.csrf_valid(item, csrf_token):
        raise AuthServiceError("csrf_failed", "Обновите страницу и повторите действие.", 403)


def check_application_upload(request: Request) -> None:
    """Проверить сессию и CSRF до чтения multipart, не удерживая блокировки на время загрузки."""
    settings = get_auth_settings()
    if settings.mode == "basic":
        return

    try:
        with contextmanager(get_db)() as session:
            service, user, item = get_current_context(request, session, settings)
            require_password_change_completed(user)
            application_secretary(user)
            try:
                _check_session_csrf(
                    request, service, item, request.headers.get(settings.csrf_header_name)
                )
            except AuthServiceError:
                write_auth_event(
                    session,
                    "csrf.rejected",
                    "denied",
                    actor_user_id=user.id,
                    object_type="session",
                    object_id=item.id,
                    ip_address=_request_ip(request),
                    user_agent=_request_agent(request, settings),
                )
                session.commit()
                raise
    except SQLAlchemyError as error:
        raise AuthServiceError(
            "audit_unavailable", "Сервис временно недоступен. Повторите попытку позже.", 503
        ) from error


def _admin_user_page(session: Session, cursor: str | None, limit: int) -> AdminUserPage:
    statement = select(User)
    try:
        decoded = decode_audit_cursor(cursor)
    except AuditCursorError as error:
        raise AdminAccountError(
            "invalid_request", "Курсор имеет недопустимый формат.", 422
        ) from error
    if decoded is not None:
        created_at, identifier = decoded
        statement = statement.where(
            or_(
                User.created_at < created_at,
                and_(User.created_at == created_at, User.id < identifier),
            )
        )
    rows = list(
        session.scalars(
            statement.order_by(User.created_at.desc(), User.id.desc()).limit(limit + 1)
        ).all()
    )
    next_cursor = None
    if len(rows) > limit:
        last = rows.pop()
        next_cursor = encode_audit_cursor(last.created_at, last.id)
    return AdminUserPage(
        items=[AdminUserView.model_validate(user) for user in rows], next_cursor=next_cursor
    )


def _audit_view(event: object) -> AuditEventView:
    item = event
    details = item.details if item.object_type != "application" else {}
    return AuditEventView(
        occurred_at=item.occurred_at,
        id=item.id,
        actor_user_id=item.actor_user_id,
        action=item.action,
        object_type=item.object_type,
        object_id=item.object_id,
        outcome=item.outcome,
        ip_address=str(item.ip_address) if item.ip_address is not None else None,
        user_agent=safe_user_agent(item.user_agent),
        details=details,
    )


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


@router.post("/users", response_model=AdminUserView, status_code=201)
def create_user(
    payload: AdminUserCreate,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AdminUserView | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        user = _admin_service(service).create(
            session, actor.id, payload.login, payload.role, payload.temporary_password
        )
        return AdminUserView.model_validate(user)
    except AdminAccountError as error:
        session.rollback()
        return _admin_error(error)
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.get("/users", response_model=AdminUserPage)
def list_users(
    session: DB,
    context: AdminContext,
    cursor: str | None = Query(None, max_length=512),
    limit: int = Query(50, ge=1, le=100),
) -> AdminUserPage | JSONResponse:
    try:
        return _admin_user_page(session, cursor, limit)
    except AdminAccountError as error:
        return _admin_error(error)


@router.patch("/users/{user_id}", response_model=AdminUserView)
def patch_user(
    user_id: UUID,
    payload: AdminUserPatch,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AdminUserView | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        user = _admin_service(service).patch(
            session,
            actor.id,
            user_id,
            is_active=payload.is_active,
            role=payload.role,
        )
        return AdminUserView.model_validate(user)
    except AdminAccountError as error:
        session.rollback()
        return _admin_error(error)
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.post("/users/{user_id}/unlock", status_code=204, response_model=None)
def unlock_user(
    user_id: UUID,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> Response | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        _admin_service(service).unlock(session, actor.id, user_id)
        return Response(status_code=204)
    except AdminAccountError as error:
        session.rollback()
        return _admin_error(error)
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.post("/users/{user_id}/reset-password", status_code=204, response_model=None)
def reset_user_password(
    user_id: UUID,
    payload: AdminResetPassword,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> Response | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        _admin_service(service).reset_password(
            session, actor.id, user_id, payload.temporary_password
        )
        return Response(status_code=204)
    except AdminAccountError as error:
        session.rollback()
        return _admin_error(error)
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.post("/users/{user_id}/sessions/revoke-all", status_code=204, response_model=None)
def revoke_user_sessions(
    user_id: UUID,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> Response | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        _admin_service(service).revoke_sessions(session, actor.id, user_id)
        return Response(status_code=204)
    except AdminAccountError as error:
        session.rollback()
        return _admin_error(error)
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.get("/users/{user_id}/capabilities", response_model=list[CapabilityView])
def list_capabilities(
    user_id: UUID,
    session: DB,
    context: AdminContext,
) -> list[CapabilityView] | JSONResponse:
    if session.get(User, user_id) is None:
        return _admin_error(AdminAccountError("not_found", "Пользователь не найден.", 404))
    rows = session.scalars(
        select(UserCapability)
        .where(UserCapability.user_id == user_id)
        .order_by(UserCapability.capability)
    ).all()
    return [CapabilityView.model_validate(row, from_attributes=True) for row in rows]


@router.post("/users/{user_id}/capabilities", response_model=CapabilityView, status_code=201)
def add_capability(
    user_id: UUID,
    payload: CapabilityChange,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> CapabilityView | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        if session.get(User, user_id) is None:
            return _admin_error(AdminAccountError("not_found", "Пользователь не найден.", 404))
        grant_capability(session, user_id, payload.capability, actor.id)
        session.commit()
        row = session.scalar(
            select(UserCapability).where(
                UserCapability.user_id == user_id,
                UserCapability.capability == payload.capability,
            )
        )
        assert row is not None
        return CapabilityView.model_validate(row, from_attributes=True)
    except ValueError:
        session.rollback()
        return _admin_error(AdminAccountError("invalid_request", "Недопустимое право.", 422))
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.delete("/users/{user_id}/capabilities/{capability}", status_code=204, response_model=None)
def remove_capability(
    user_id: UUID,
    capability: str,
    session: DB,
    request: Request,
    context: AdminContext,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> Response | JSONResponse:
    service, actor, item = context
    try:
        _check_session_csrf(request, service, item, csrf_token)
        revoke_capability(session, user_id, capability)
        session.commit()
        return Response(status_code=204)
    except ValueError:
        session.rollback()
        return _admin_error(AdminAccountError("invalid_request", "Недопустимое право.", 422))
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.get("/audit", response_model=AuditEventPage)
def read_audit(
    session: DB,
    context: AuditContext,
    from_time: datetime | None = Query(None, alias="from"),  # noqa: B008
    to_time: datetime | None = Query(None, alias="to"),  # noqa: B008
    action: str | None = Query(None, max_length=64),
    actor_user_id: UUID | None = None,
    outcome: str | None = Query(None, max_length=32),
    cursor: str | None = Query(None, max_length=512),
    limit: int = Query(50, ge=1, le=100),
) -> AuditEventPage | JSONResponse:
    service, actor, _ = context
    try:
        events = audit_query(
            session,
            from_time=from_time,
            to_time=to_time,
            action=action,
            actor_user_id=actor_user_id,
            outcome=outcome,
            cursor=cursor,
            limit=limit,
        )
        write_audit_event(session, "audit.viewed", actor_user_id=actor.id)
        if len(events) > limit:
            last = events.pop()
            next_cursor = encode_audit_cursor(last.occurred_at, last.id)
        else:
            next_cursor = None
        return AuditEventPage(
            items=[_audit_view(event) for event in events], next_cursor=next_cursor
        )
    except AuditCursorError:
        return _admin_error(
            AdminAccountError("invalid_request", "Курсор имеет недопустимый формат.", 422)
        )
    except SQLAlchemyError:
        session.rollback()
        return _audit_unavailable_error()


@router.get("/audit/export", response_class=StreamingResponse, response_model=None)
def export_audit(
    session: DB,
    context: AuditContext,
    from_time: datetime | None = Query(None, alias="from"),  # noqa: B008
    to_time: datetime | None = Query(None, alias="to"),  # noqa: B008
    limit: int = Query(1000, ge=1, le=10000),  # noqa: B008
) -> StreamingResponse | JSONResponse:
    service, actor, _ = context
    if from_time is None or to_time is None or to_time < from_time:
        return _admin_error(
            AdminAccountError("invalid_request", "Нужно указать корректный период.", 422)
        )
    now = datetime.now(UTC)
    if (to_time - from_time).days > 31 or to_time > now:
        return _admin_error(
            AdminAccountError("invalid_request", "Период экспорта слишком большой.", 422)
        )
    try:
        if count_recent_exports(session, actor.id, now - timedelta(minutes=10)) >= 3:
            return _admin_error(
                AdminAccountError("too_many_attempts", "Повторите попытку позже.", 429)
            )
        events = audit_query(
            session,
            from_time=from_time,
            to_time=to_time,
            limit=limit,
        )[:limit]
        write_audit_event(session, "audit.exported", actor_user_id=actor.id)
        session.commit()
    except (AuditCursorError, SQLAlchemyError):
        session.rollback()
        return _audit_unavailable_error()

    def lines():
        for event in events:
            yield json.dumps(_audit_view(event).model_dump(mode="json"), ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson")
