"""API записи метаданных пилотного тестирования."""

from __future__ import annotations

from collections.abc import Generator
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app.api.auth import application_user
from app.config import PilotDataSettings, get_test_data_settings
from app.models import (
    Application,
    ApplicationAIResult,
    ApplicationDiagnosis,
    ApplicationItem,
    ItemCheck,
    PilotAttempt,
    PilotEvaluation,
    PilotEvent,
    User,
)
from app.schemas.pilot_api import (
    PilotAttemptCreate,
    PilotAttemptView,
    PilotConfigView,
    PilotEvaluationCreate,
    PilotEventBatch,
)
from app.services.pilot_data import participant_alias

router = APIRouter(prefix="/pilot", tags=["pilot"])


@router.get("/config", response_model=PilotConfigView)
def pilot_config(
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> PilotConfigView:
    return PilotConfigView(
        enabled=settings.mode == "metadata",
        catalog_version=settings.event_catalog_version,
        notice_version="pilot-notice.1",
    )


def get_session() -> Generator[Session, None, None]:
    from app.db.session import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def require_metadata_mode(
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> None:
    if settings.mode != "metadata":
        raise HTTPException(status_code=404, detail="Страница не найдена.")


def require_pilot_user(user: Annotated[User | None, Depends(application_user)]) -> User:
    if user is None:
        raise HTTPException(status_code=403, detail="Недостаточно прав.")
    return user


@router.post(
    "/attempts",
    response_model=PilotAttemptView,
    status_code=201,
    dependencies=[Depends(require_metadata_mode)],
)
def create_attempt(
    body: PilotAttemptCreate,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> PilotAttempt:
    if body.retry_of is not None:
        previous = session.scalar(
            select(PilotAttempt).where(
                PilotAttempt.id == body.retry_of,
                PilotAttempt.actor_user_id == user.id,
            )
        )
        if previous is None:
            raise HTTPException(status_code=404, detail="Попытка не найдена.")
    attempt = PilotAttempt(
        pilot_id=body.pilot_id,
        participant_alias=participant_alias(str(user.id), settings),
        actor_user_id=user.id,
        example_code=body.example_code,
        example_version=body.example_version,
        retry_of=body.retry_of,
    )
    session.add(attempt)
    session.commit()
    session.refresh(attempt)
    return attempt


@router.post(
    "/events",
    status_code=202,
    dependencies=[Depends(require_metadata_mode)],
)
def record_events(
    body: PilotEventBatch,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
) -> dict[str, int]:
    attempt_ids = {event.attempt_id for event in body.events}
    attempts = {
        attempt.id: attempt
        for attempt in session.scalars(
            select(PilotAttempt).where(
                PilotAttempt.id.in_(attempt_ids), PilotAttempt.actor_user_id == user.id
            )
        )
    }
    if len(attempts) != len(attempt_ids):
        raise HTTPException(status_code=404, detail="Попытка не найдена.")
    inserted = 0
    for event in body.events:
        if session.scalar(
            select(PilotEvent.id).where(
                PilotEvent.attempt_id == event.attempt_id,
                PilotEvent.event_id == event.event_id,
            )
        ):
            continue
        session.add(
            PilotEvent(
                **event.model_dump(),
                actor_user_id=user.id,
            )
        )
        inserted += 1
    session.commit()
    return {"accepted": inserted, "duplicates": len(body.events) - inserted}


evaluation_router = APIRouter(prefix="/applications", tags=["pilot"])


@evaluation_router.post(
    "/{application_id}/pilot-evaluations",
    status_code=201,
    dependencies=[Depends(require_metadata_mode)],
)
def create_evaluation(
    application_id: UUID,
    body: PilotEvaluationCreate,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
) -> dict[str, UUID]:
    application = session.scalar(
        select(Application).where(
            Application.id == application_id,
            Application.created_by == user.id,
        )
    )
    if application is None:
        raise HTTPException(status_code=404, detail="Заявка не найдена.")
    attempt = None
    if body.attempt_id is not None:
        attempt = session.scalar(
            select(PilotAttempt).where(
                PilotAttempt.id == body.attempt_id,
                PilotAttempt.actor_user_id == user.id,
                PilotAttempt.application_id == application_id,
            )
        )
        if attempt is None:
            raise HTTPException(status_code=404, detail="Попытка не найдена.")
    item = session.scalar(
        select(ApplicationItem).where(
            ApplicationItem.id == body.item_id,
            ApplicationItem.application_id == application_id,
        )
    )
    diagnosis = session.scalar(
        select(ApplicationDiagnosis).where(
            ApplicationDiagnosis.id == body.diagnosis_id,
            ApplicationDiagnosis.application_id == application_id,
        )
    )
    check = session.scalar(
        select(ItemCheck).where(
            ItemCheck.item_id == body.item_id,
            ItemCheck.diagnosis_id == body.diagnosis_id,
        )
    )
    if item is None or diagnosis is None or check is None:
        raise HTTPException(status_code=404, detail="Пара заявки не найдена.")
    if attempt is not None and (
        body.example_code != attempt.example_code or body.example_version != attempt.example_version
    ):
        raise HTTPException(status_code=422, detail="Версия учебного примера не совпадает.")
    fingerprint = None
    shown: dict[str, object] = {}
    if body.phase in {"shown", "after_view"}:
        report = session.get(ApplicationAIResult, application_id)
        if report is None:
            raise HTTPException(status_code=409, detail="Результат для оценки недоступен.")
        fingerprint = sha256(
            f"{report.saved_at.isoformat()}:{report.backend_revision}:{report.ai_revision}".encode()
        ).hexdigest()
        shown = next(
            (
                value
                for value in report.checks
                if value.get("item_id") == str(body.item_id)
                and value.get("diagnosis_id") == str(body.diagnosis_id)
            ),
            {},
        )
    evaluation = PilotEvaluation(
        attempt_id=body.attempt_id,
        actor_user_id=user.id,
        session_id=None,
        example_code=body.example_code,
        example_version=body.example_version,
        pair_code=body.pair_code,
        item_id=body.item_id,
        diagnosis_id=body.diagnosis_id,
        item_check_id=check.id,
        result_fingerprint=fingerprint,
        phase=body.phase,
        category=body.category,
        shown_category=(check.category.value if body.phase == "shown" else None),
        ai_rule_category=shown.get("ai_rule_category"),
        ai_proposed_category=shown.get("ai_proposed_category"),
        classification_basis=shown.get("classification_basis"),
        conflict=shown.get("conflict"),
        evidence_status=shown.get("form_status"),
        review_required=check.needs_review,
        empty_category_reason=(shown.get("reasons") or [None])[0],
        generation_mode=shown.get("generation_mode"),
        backend_revision=(
            report.backend_revision if body.phase in {"shown", "after_view"} else None
        ),
        ai_revision=(report.ai_revision if body.phase in {"shown", "after_view"} else None),
        reference_version=check.reference_version,
        seen_before=body.seen_before,
        rating=body.rating,
        reason_code=body.reason_code,
        a_citation_explicit=body.a_citation_explicit,
        helped=body.helped,
        completion_stage=body.completion_stage,
    )
    session.add(evaluation)
    session.commit()
    return {"id": evaluation.id}
