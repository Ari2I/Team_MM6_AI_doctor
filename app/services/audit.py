"""Версионированные безопасные детали CLI-событий; произвольный JSON запрещён."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models import AuditEvent

CliReason = Literal["bootstrap", "create", "activation", "deactivation", "reset"]
CliAction = Literal[
    "account.created", "account.disabled", "account.unlocked", "password.reset_completed"
]

ApplicationAction = Literal[
    "application.created",
    "application.viewed",
    "application.ai_report_viewed",
    "application.report_downloaded",
]

AdminAction = Literal[
    "account.created",
    "account.disabled",
    "account.role_changed",
    "account.unlocked",
    "account.sessions_revoked",
    "password.reset_completed",
]


class ApplicationAuditDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["application.1"] = "application.1"


class AccessDeniedDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    route: Literal[
        "applications.card",
        "applications.ai_report",
        "applications.report",
        "applications.list",
        "applications.create",
    ]
    requested_uuid: UUID


class OwnershipAssignedDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: Literal["legacy_assignment"] = "legacy_assignment"
    reason_code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    executor: Literal["cli"] = "cli"


class AdminAuditDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["admin.1"] = "admin.1"
    origin: Literal["api"] = "api"


class AuditReadDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["audit.1"] = "audit.1"
    origin: Literal["api"] = "api"


class AuditUnavailable(RuntimeError):
    """Аудит нельзя записать, поэтому защищённая операция не выполняется."""


class PilotAuditDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["pilot-audit.1"] = "pilot-audit.1"


def write_pilot_admin_event(
    session: Session,
    action: Literal["test_data.exported", "test_data.purged", "test_data.mode_changed"],
    *,
    actor_user_id: UUID | None,
) -> None:
    session.execute(
        insert(AuditEvent.__table__)
        .inline()
        .values(
            actor_user_id=actor_user_id,
            action=action,
            object_type="audit",
            object_id=None,
            outcome="success",
            details=PilotAuditDetails().model_dump(),
        )
    )


def write_application_event(
    session: Session,
    action: ApplicationAction,
    application_id: UUID,
    *,
    actor_user_id: UUID,
) -> None:
    session.execute(
        insert(AuditEvent.__table__)
        .inline()
        .values(
            actor_user_id=actor_user_id,
            action=action,
            object_type="application",
            object_id=application_id,
            outcome="success",
            details=ApplicationAuditDetails().model_dump(),
        )
    )


def write_access_denied(
    actor_user_id: UUID | None,
    route: str,
    requested_uuid: UUID,
) -> None:
    """Записать отказ отдельной транзакцией с ограничением частоты на субъекта."""
    from app.db.session import SessionLocal

    details = AccessDeniedDetails(route=route, requested_uuid=requested_uuid)
    try:
        with SessionLocal() as session, session.begin():
            since = datetime.now(UTC) - timedelta(minutes=1)
            from app.services.audit_reader import count_recent_access_denied

            if count_recent_access_denied(session, actor_user_id, since) >= 20:
                return
            session.execute(
                insert(AuditEvent.__table__)
                .inline()
                .values(
                    actor_user_id=actor_user_id,
                    action="access.denied",
                    object_type="route",
                    object_id=requested_uuid,
                    outcome="denied",
                    details=details.model_dump(mode="json"),
                )
            )
    except Exception as error:
        raise AuditUnavailable from error


def write_ownership_assigned(
    session: Session, application_id: UUID, user_id: UUID, reason_code: str
) -> None:
    session.execute(
        insert(AuditEvent.__table__)
        .inline()
        .values(
            actor_user_id=None,
            action="ownership.assigned",
            object_type="application",
            object_id=application_id,
            outcome="success",
            details=OwnershipAssignedDetails(reason_code=reason_code).model_dump(),
        )
    )


def write_admin_event(
    session: Session,
    action: AdminAction,
    *,
    actor_user_id: UUID,
    object_id: UUID | None,
    outcome: Literal["success", "failure"] = "success",
) -> None:
    session.execute(
        insert(AuditEvent.__table__)
        .inline()
        .values(
            actor_user_id=actor_user_id,
            action=action,
            object_type="user",
            object_id=object_id,
            outcome=outcome,
            details=AdminAuditDetails().model_dump(),
        )
    )


def write_audit_event(
    session: Session,
    action: Literal["audit.viewed", "audit.exported"],
    *,
    actor_user_id: UUID,
) -> None:
    session.execute(
        insert(AuditEvent.__table__)
        .inline()
        .values(
            actor_user_id=actor_user_id,
            action=action,
            object_type="audit",
            object_id=None,
            outcome="success",
            details=AuditReadDetails().model_dump(),
        )
    )


class CliAuditDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["cli.1"] = "cli.1"
    origin: Literal["cli"] = "cli"
    reason: CliReason


def write_cli_event(
    session: Session,
    action: CliAction,
    reason: CliReason,
    object_id: UUID | None,
    *,
    success: bool,
) -> None:
    details = CliAuditDetails(reason=reason)
    # actor_user_id=NULL denotes the local operator; details.origin explicitly marks CLI.
    session.add(
        AuditEvent(
            actor_user_id=None,
            action=action,
            object_type="user",
            object_id=object_id,
            outcome="success" if success else "failure",
            details=details.model_dump(),
        )
    )
    session.flush()


AuthAction = Literal[
    "login.success",
    "login.failure",
    "logout",
    "session.revoke_all",
    "account.locked",
    "account.unlocked",
    "password.changed",
    "csrf.rejected",
    "session.expired",
    "access.denied",
]
AuthOutcome = Literal[
    "success", "failure", "invalid_credentials", "locked", "disabled", "denied", "expired"
]


class AuthAuditDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["auth.1"] = "auth.1"
    origin: Literal["api"] = "api"


def write_auth_event(
    session: Session,
    action: AuthAction,
    outcome: AuthOutcome,
    *,
    actor_user_id: UUID | None = None,
    object_type: Literal["user", "session", "route"] = "user",
    object_id: UUID | None = None,
    ip_address: str | None = None,
    user_agent: str = "",
) -> None:
    # Explicit INSERT without RETURNING supports the A1 INSERT-only runtime role.
    session.execute(
        insert(AuditEvent.__table__)
        .inline()
        .values(
            actor_user_id=actor_user_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            outcome=outcome,
            ip_address=ip_address,
            user_agent=user_agent,
            details=AuthAuditDetails().model_dump(),
        )
    )
