"""Версионированные безопасные детали CLI-событий; произвольный JSON запрещён."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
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
