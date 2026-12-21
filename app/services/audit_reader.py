"""Единственная точка SELECT к audit_events для прикладного кода."""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import AuditEvent


class AuditCursorError(ValueError):
    pass


def encode_audit_cursor(occurred_at: datetime, identifier: UUID) -> str:
    payload = json.dumps(
        {"occurred_at": occurred_at.isoformat(), "id": str(identifier)},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def decode_audit_cursor(value: str | None) -> tuple[datetime, UUID] | None:
    if not value:
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        payload = json.loads(raw)
        occurred_at = datetime.fromisoformat(payload["occurred_at"])
        identifier = UUID(payload["id"])
    except (
        ValueError,
        KeyError,
        TypeError,
        UnicodeError,
        binascii.Error,
        json.JSONDecodeError,
    ) as error:
        raise AuditCursorError from error
    if occurred_at.tzinfo is None:
        raise AuditCursorError
    return occurred_at, identifier


def audit_query(
    session: Session,
    *,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
    action: str | None = None,
    actor_user_id: UUID | None = None,
    outcome: str | None = None,
    cursor: str | None = None,
    limit: int = 100,
) -> list[AuditEvent]:
    statement = select(AuditEvent)
    predicates = []
    if from_time is not None:
        predicates.append(AuditEvent.occurred_at >= from_time)
    if to_time is not None:
        predicates.append(AuditEvent.occurred_at <= to_time)
    if action is not None:
        predicates.append(AuditEvent.action == action)
    if actor_user_id is not None:
        predicates.append(AuditEvent.actor_user_id == actor_user_id)
    if outcome is not None:
        predicates.append(AuditEvent.outcome == outcome)
    decoded = decode_audit_cursor(cursor)
    if decoded is not None:
        occurred_at, identifier = decoded
        predicates.append(
            or_(
                AuditEvent.occurred_at < occurred_at,
                and_(
                    AuditEvent.occurred_at == occurred_at,
                    AuditEvent.id < identifier,
                ),
            )
        )
    if predicates:
        statement = statement.where(*predicates)
    return list(
        session.scalars(
            statement.order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc()).limit(limit + 1)
        ).all()
    )


def count_recent_exports(session: Session, actor_user_id: UUID, since: datetime) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.action == "audit.exported",
                AuditEvent.actor_user_id == actor_user_id,
                AuditEvent.occurred_at >= since,
            )
        )
        or 0
    )


def count_recent_access_denied(
    session: Session, actor_user_id: UUID | None, since: datetime
) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.action == "access.denied",
                AuditEvent.actor_user_id == actor_user_id,
                AuditEvent.occurred_at >= since,
            )
        )
        or 0
    )


def retention_dry_run(
    session: Session, before: datetime | None = None
) -> tuple[int, datetime | None, datetime | None]:
    statement = select(
        func.count(), func.min(AuditEvent.occurred_at), func.max(AuditEvent.occurred_at)
    )
    if before is not None:
        statement = statement.where(AuditEvent.occurred_at < before)
    count, first, last = session.execute(statement).one()
    return int(count or 0), first, last
