"""Проверка и изменение явно выданных capability-пpaв."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import UserCapability
from app.models.auth import CAPABILITIES


def has_capability(session: Session, user_id: UUID, capability: str) -> bool:
    if capability not in CAPABILITIES:
        return False
    return (
        session.scalar(
            select(UserCapability.id).where(
                UserCapability.user_id == user_id,
                UserCapability.capability == capability,
            )
        )
        is not None
    )


def grant_capability(session: Session, user_id: UUID, capability: str, granted_by: UUID) -> None:
    if capability not in CAPABILITIES:
        raise ValueError("Недопустимое право.")
    if not has_capability(session, user_id, capability):
        session.add(UserCapability(user_id=user_id, capability=capability, granted_by=granted_by))


def revoke_capability(session: Session, user_id: UUID, capability: str) -> None:
    if capability not in CAPABILITIES:
        raise ValueError("Недопустимое право.")
    session.execute(
        delete(UserCapability).where(
            UserCapability.user_id == user_id,
            UserCapability.capability == capability,
        )
    )
