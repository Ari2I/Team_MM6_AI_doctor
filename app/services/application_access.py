"""Проверки доступа к заявкам и безопасная обработка ошибок аудита."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_auth_settings
from app.models import Application, ApplicationItem, ItemCheck, User, UserRole
from app.services.audit import AuditUnavailable, write_access_denied

NOT_FOUND = "Заявка не найдена."


def application_owner_predicate(application_id: UUID, user_id: UUID):
    return (Application.id == application_id, Application.created_by == user_id)


def load_owned_application(
    session: Session, application_id: UUID, user: User
) -> Application | None:
    """Сначала применить owner WHERE, затем загружать дочерние строки."""
    return session.scalar(
        select(Application)
        .where(*application_owner_predicate(application_id, user.id))
        .options(
            selectinload(Application.diagnoses),
            selectinload(Application.items)
            .selectinload(ApplicationItem.item_checks)
            .selectinload(ItemCheck.diagnosis),
            selectinload(Application.validation_issues),
        )
    )


def application_not_found() -> dict[str, list[dict[str, str | None]]]:
    return {
        "errors": [
            {
                "level": "error",
                "code": "not_found",
                "message": NOT_FOUND,
                "row": None,
                "column": None,
            }
        ]
    }


def auth_mode_accounts() -> bool:
    return get_auth_settings().mode == "accounts"


def require_application_user(user: User | None = None) -> User | None:
    """Dependency marker. Реальная проверка подключается в API, чтобы basic не менялся."""
    return user


def require_secretary(user: User | None) -> User | None:
    if auth_mode_accounts() and (user is None or user.role != UserRole.SECRETARY):
        from app.services.auth import AuthServiceError

        raise AuthServiceError("forbidden", "Недостаточно прав.", 403)
    return user


def record_denied(user: User | None, route: str, application_id: UUID) -> None:
    try:
        write_access_denied(user.id if user else None, route, application_id)
    except AuditUnavailable:
        raise
