"""Версионированные безопасные детали CLI-событий; произвольный JSON запрещён."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models import AuditEvent

CliReason = Literal["bootstrap", "create", "activation", "deactivation", "reset"]
CliAction = Literal[
    "account.created", "account.disabled", "account.unlocked", "password.reset_completed"
]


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
