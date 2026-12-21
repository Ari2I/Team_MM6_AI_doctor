"""Инвентаризация и очистка просроченных данных пилота."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import PilotAttempt, PilotEvaluation, PilotEvent, PilotPipelineTrace


def retention_cutoff(days: int, now: datetime | None = None) -> datetime:
    current = now or datetime.now(UTC)
    return current - timedelta(days=days)


def retention_dry_run(session: Session, cutoff: datetime) -> dict[str, int]:
    attempts = session.scalar(
        select(func.count()).select_from(PilotAttempt).where(PilotAttempt.started_at < cutoff)
    )
    evaluations = session.scalar(
        select(func.count()).select_from(PilotEvaluation).where(PilotEvaluation.created_at < cutoff)
    )
    events = session.scalar(
        select(func.count())
        .select_from(PilotEvent)
        .join(PilotAttempt, PilotEvent.attempt_id == PilotAttempt.id)
        .where(PilotAttempt.started_at < cutoff)
    )
    traces = session.scalar(
        select(func.count())
        .select_from(PilotPipelineTrace)
        .join(PilotAttempt, PilotPipelineTrace.attempt_id == PilotAttempt.id)
        .where(PilotAttempt.started_at < cutoff)
    )
    return {
        "attempts": attempts or 0,
        "events": events or 0,
        "evaluations": evaluations or 0,
        "traces": traces or 0,
    }


def purge_expired(session: Session, cutoff: datetime) -> dict[str, int]:
    counts = retention_dry_run(session, cutoff)
    session.execute(delete(PilotEvaluation).where(PilotEvaluation.created_at < cutoff))
    session.execute(delete(PilotAttempt).where(PilotAttempt.started_at < cutoff))
    session.commit()
    return counts
