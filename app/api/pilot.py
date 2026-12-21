"""API записи метаданных пилотного тестирования."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from queue import Full
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from starlette.responses import StreamingResponse

from app.api.auth import application_user, get_current_context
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
    PilotPipelineTrace,
    PilotTaskFeedback,
    User,
    UserSession,
)
from app.schemas.pilot_api import (
    PilotAttemptCreate,
    PilotAttemptView,
    PilotConfigView,
    PilotEvaluationCreate,
    PilotEventBatch,
    PilotPurgeRequest,
    PilotTaskFeedbackCreate,
)
from app.services.audit import write_pilot_admin_event
from app.services.capabilities import has_capability
from app.services.pilot_data import participant_alias, stable_pair_code
from app.services.pilot_event_queue import EventBatch, get_pilot_event_queue
from app.services.pilot_export import build_pilot_metrics
from app.services.pilot_retention import purge_expired, retention_cutoff, retention_dry_run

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


def require_pilot_user(
    user: Annotated[User | None, Depends(application_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise HTTPException(status_code=404, detail="Страница не найдена.")
    if user is None:
        raise HTTPException(status_code=403, detail="Недостаточно прав.")
    return user


def require_pilot_write(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise HTTPException(status_code=404, detail="Страница не найдена.")
    if not has_capability(session, user.id, "test_data:write"):
        raise HTTPException(status_code=403, detail="Недостаточно прав.")
    return user


def require_pilot_export(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise HTTPException(status_code=404, detail="Страница не найдена.")
    if not has_capability(session, user.id, "test_data:export"):
        raise HTTPException(status_code=403, detail="Недостаточно прав.")
    return user


def require_pilot_read(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise HTTPException(status_code=404, detail="Страница не найдена.")
    if not has_capability(session, user.id, "test_data:read"):
        raise HTTPException(status_code=403, detail="Недостаточно прав.")
    return user


def require_pilot_purge(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise HTTPException(status_code=404, detail="Страница не найдена.")
    if not has_capability(session, user.id, "test_data:purge"):
        raise HTTPException(status_code=403, detail="Недостаточно прав.")
    return user


@router.post(
    "/attempts",
    response_model=PilotAttemptView,
    status_code=201,
    dependencies=[Depends(require_metadata_mode), Depends(require_pilot_write)],
)
def create_attempt(
    body: PilotAttemptCreate,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
    auth_context: Annotated[tuple[object, User, UserSession], Depends(get_current_context)],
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
        session_id=auth_context[2].id,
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
    dependencies=[Depends(require_metadata_mode), Depends(require_pilot_write)],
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
    try:
        get_pilot_event_queue().enqueue(
            EventBatch(
                actor_user_id=user.id,
                events=tuple(event.model_dump() for event in body.events),
            )
        )
    except Full:
        raise HTTPException(
            status_code=503, detail="Сбор событий временно перегружен. Повторите попытку позже."
        ) from None
    return {"accepted": len(body.events), "duplicates": 0}


@router.get(
    "/export",
    response_class=StreamingResponse,
    response_model=None,
    dependencies=[Depends(require_metadata_mode), Depends(require_pilot_export)],
)
def export_pilot_data(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    from_time: datetime | None = Query(None, alias="from"),  # noqa: B008
    to_time: datetime | None = Query(None, alias="to"),  # noqa: B008
    kind: str = Query("events", pattern="^(attempts|events|evaluations|traces)$"),
    format: str = Query("csv", pattern="^(csv|jsonl|zip)$"),
    limit: int = Query(10000, ge=1, le=100000),
) -> StreamingResponse:
    now = datetime.now(UTC)
    if from_time is None or to_time is None or to_time < from_time:
        raise HTTPException(status_code=422, detail="Нужно указать корректный период.")
    if to_time > now or to_time - from_time > timedelta(days=31):
        raise HTTPException(status_code=422, detail="Период экспорта слишком большой.")

    def row_data(row: object) -> dict[str, object]:
        values: dict[str, object] = {}
        for column in row.__table__.columns:
            value = getattr(row, column.name)
            values[column.name] = value.isoformat() if isinstance(value, datetime) else value
        return values

    models = {
        "attempts": PilotAttempt,
        "events": PilotEvent,
        "evaluations": PilotEvaluation,
        "traces": PilotPipelineTrace,
    }
    if format == "zip":
        archive = io.BytesIO()
        total = 0
        summary: dict[str, object] = {
            "schema_version": "pilot-export-summary.1",
            "from": from_time.isoformat(),
            "to": to_time.isoformat(),
            "limit": limit,
            "tables": {},
        }
        dictionary: dict[str, object] = {
            "schema_version": "pilot-field-dictionary.1",
            "tables": {},
        }
        export_rows: dict[str, list[dict[str, object]]] = {}
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for name, table in (
                ("attempts", PilotAttempt),
                ("events", PilotEvent),
                ("pairs", PilotEvaluation),
                ("evaluations", PilotEvaluation),
            ):
                timestamp_column = table.started_at if name == "attempts" else table.created_at
                table_rows = session.scalars(
                    select(table)
                    .where(timestamp_column >= from_time, timestamp_column <= to_time)
                    .order_by(timestamp_column, table.id)
                    .limit(limit + 1)
                ).all()
                total += len(table_rows)
                if total > limit:
                    raise HTTPException(
                        status_code=413, detail="Размер выгрузки превышает допустимый лимит."
                    )
                values = [row_data(row) for row in table_rows]
                export_rows[name] = values
                summary["tables"][name] = {"rows": len(values)}
                fields = (
                    list(values[0])
                    if values
                    else [column.name for column in table.__table__.columns]
                )
                text = io.StringIO(newline="")
                writer = csv.DictWriter(text, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(values)
                output.writestr(f"{name}.csv", text.getvalue())
                dictionary["tables"][name] = {
                    "source": table.__tablename__,
                    "fields": [
                        {
                            "name": column.name,
                            "type": str(column.type),
                            "contains_content": False,
                        }
                        for column in table.__table__.columns
                    ],
                }
            output.writestr(
                "summary.json",
                json.dumps(
                    summary
                    | {
                        "metrics": build_pilot_metrics(
                            export_rows.get("attempts", []),
                            export_rows.get("evaluations", []),
                            export_rows.get("events", []),
                        )
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            output.writestr(
                "field_dictionary.json",
                json.dumps(dictionary, ensure_ascii=False, indent=2),
            )
        write_pilot_admin_event(session, "test_data.exported", actor_user_id=user.id)
        session.commit()
        return StreamingResponse(
            iter([archive.getvalue()]),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="pilot-export.zip"'},
        )
    model = models[kind]
    timestamp = model.started_at if kind == "attempts" else model.created_at
    rows = session.scalars(
        select(model)
        .where(timestamp >= from_time, timestamp <= to_time)
        .order_by(timestamp, model.id)
        .limit(limit + 1)
    ).all()
    if len(rows) > limit:
        raise HTTPException(status_code=413, detail="Размер выгрузки превышает допустимый лимит.")

    values = [row_data(row) for row in rows]
    if format == "jsonl":
        body = "".join(
            json.dumps(value, ensure_ascii=False, default=str) + "\n" for value in values
        )
        media_type = "application/x-ndjson"
        filename = f"pilot-{kind}.jsonl"
    else:
        fields = list(values[0]) if values else [column.name for column in model.__table__.columns]
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(values)
        body = output.getvalue()
        media_type = "text/csv; charset=utf-8"
        filename = f"pilot-{kind}.csv"
    write_pilot_admin_event(session, "test_data.exported", actor_user_id=user.id)
    session.commit()
    return StreamingResponse(
        iter([body]),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/traces/{trace_id}",
    response_model=dict[str, object],
    dependencies=[Depends(require_metadata_mode), Depends(require_pilot_read)],
)
def get_pilot_trace(
    trace_id: UUID,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
) -> dict[str, object]:
    row = session.scalar(
        select(PilotPipelineTrace)
        .join(PilotAttempt, PilotPipelineTrace.attempt_id == PilotAttempt.id)
        .where(PilotPipelineTrace.trace_id == trace_id, PilotAttempt.actor_user_id == user.id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Трасса не найдена.")
    return {
        "trace_id": row.trace_id,
        "attempt_id": row.attempt_id,
        "application_id": row.application_id,
        "stage": row.stage,
        "status": row.status,
        "duration_ms": row.duration_ms,
        "catalog_version": row.catalog_version,
        "backend_revision": row.backend_revision,
        "ai_revision": row.ai_revision,
        "reference_version": row.reference_version,
        "error_code": row.error_code,
        "created_at": row.created_at,
    }


@router.post(
    "/completions",
    status_code=201,
    dependencies=[Depends(require_metadata_mode), Depends(require_pilot_write)],
)
def create_task_feedback(
    body: PilotTaskFeedbackCreate,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
) -> dict[str, UUID]:
    attempt = session.scalar(
        select(PilotAttempt).where(
            PilotAttempt.id == body.attempt_id,
            PilotAttempt.actor_user_id == user.id,
        )
    )
    if attempt is None:
        raise HTTPException(status_code=404, detail="Попытка не найдена.")
    if body.example_code != attempt.example_code or body.example_version != attempt.example_version:
        raise HTTPException(status_code=422, detail="Версия учебного примера не совпадает.")
    feedback = PilotTaskFeedback(
        attempt_id=attempt.id,
        actor_user_id=user.id,
        example_code=body.example_code,
        example_version=body.example_version,
        helped=body.helped,
        completion_stage=body.completion_stage,
        rating=body.rating,
    )
    session.add(feedback)
    session.commit()
    return {"id": feedback.id}


test_data_router = APIRouter(prefix="/test-data", tags=["pilot"])


@test_data_router.post(
    "/purge",
    response_model=dict[str, object],
    dependencies=[Depends(require_pilot_purge)],
)
def purge_pilot_data(
    body: PilotPurgeRequest,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> dict[str, object]:
    cutoff = body.before or retention_cutoff(settings.retention_days)
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=UTC)
    counts = retention_dry_run(session, cutoff) if body.dry_run else purge_expired(session, cutoff)
    if not body.dry_run:
        write_pilot_admin_event(session, "test_data.purged", actor_user_id=user.id)
        session.commit()
    return {"dry_run": body.dry_run, "before": cutoff, "counts": counts}


evaluation_router = APIRouter(prefix="/applications", tags=["pilot"])


@evaluation_router.post(
    "/{application_id}/pilot-evaluations",
    status_code=201,
    dependencies=[Depends(require_metadata_mode), Depends(require_pilot_write)],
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
    pair_code = stable_pair_code(
        body.example_code, body.example_version, item.row_number, diagnosis.name
    )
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
        pair_code=pair_code,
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
