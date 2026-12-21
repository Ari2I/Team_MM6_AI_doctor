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
from app.services.pilot_export import (
    PAIR_EXPORT_FIELDS,
    build_pair_export_rows,
    build_pilot_metrics,
)
from app.services.pilot_retention import purge_expired, retention_cutoff, retention_dry_run

router = APIRouter(prefix="/pilot", tags=["pilot"])


def pilot_error(code: str, status_code: int) -> HTTPException:
    return HTTPException(status_code=status_code, headers={"X-Pilot-Error": code})


@router.get("/config", response_model=PilotConfigView)
def pilot_config(
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> PilotConfigView:
    return PilotConfigView(
        enabled=settings.mode == "metadata",
        catalog_version=settings.event_catalog_version,
        notice_version="pilot-notice.1",
        retention_days=settings.retention_days,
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
        raise pilot_error("collection_disabled", 404)


def require_pilot_user(
    user: Annotated[User | None, Depends(application_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise pilot_error("collection_disabled", 404)
    if user is None:
        raise pilot_error("forbidden", 403)
    return user


def require_pilot_write(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise pilot_error("collection_disabled", 404)
    if not has_capability(session, user.id, "test_data:write"):
        raise pilot_error("forbidden", 403)
    return user


def require_pilot_export(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise pilot_error("collection_disabled", 404)
    if not has_capability(session, user.id, "test_data:export"):
        raise pilot_error("forbidden", 403)
    return user


def require_pilot_read(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise pilot_error("collection_disabled", 404)
    if not has_capability(session, user.id, "test_data:read"):
        raise pilot_error("forbidden", 403)
    return user


def require_pilot_purge(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User, Depends(require_pilot_user)],
    settings: Annotated[PilotDataSettings, Depends(get_test_data_settings)],
) -> User:
    if settings.mode != "metadata":
        raise pilot_error("collection_disabled", 404)
    if not has_capability(session, user.id, "test_data:purge"):
        raise pilot_error("forbidden", 403)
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
            raise pilot_error("not_found", 404)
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
        raise pilot_error("not_found", 404)
    try:
        get_pilot_event_queue().enqueue(
            EventBatch(
                actor_user_id=user.id,
                events=tuple(event.model_dump() for event in body.events),
            )
        )
    except Full:
        raise pilot_error("collection_overloaded", 503) from None
    return {"accepted": len(body.events), "duplicates": 0}


def _pilot_export_query(
    table: type[object],
    timestamp_column: object,
    from_time: datetime,
    to_time: datetime,
    pilot_id: str | None,
):
    query = select(table).where(timestamp_column >= from_time, timestamp_column <= to_time)
    if pilot_id is not None:
        if table is PilotAttempt:
            query = query.where(PilotAttempt.pilot_id == pilot_id)
        else:
            query = query.join(PilotAttempt, table.attempt_id == PilotAttempt.id).where(
                PilotAttempt.pilot_id == pilot_id
            )
    return query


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
    pilot_id: str | None = Query(None, max_length=128),
) -> StreamingResponse:
    now = datetime.now(UTC)
    if from_time is None or to_time is None or to_time < from_time:
        raise pilot_error("invalid_request", 422)
    if to_time > now or to_time - from_time > timedelta(days=31):
        raise pilot_error("invalid_request", 422)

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
            "pilot_id": pilot_id,
            "tables": {},
        }
        dictionary: dict[str, object] = {
            "schema_version": "pilot-field-dictionary.1",
            "tables": {},
        }
        export_rows: dict[str, list[dict[str, object]]] = {}

        def write_table(
            name: str,
            values: list[dict[str, object]],
            source: str,
            types: dict[str, str] | None = None,
        ) -> None:
            fields = (
                list(values[0]) if values else list(PAIR_EXPORT_FIELDS) if name == "pairs" else []
            )
            if not fields:
                fields = [column.name for column in models[name].__table__.columns]
            text = io.StringIO(newline="")
            writer = csv.DictWriter(text, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(values)
            output.writestr(f"{name}.csv", text.getvalue())
            dictionary["tables"][name] = {
                "source": source,
                "fields": [
                    {
                        "name": field,
                        "type": (types or {}).get(
                            field, "projection" if name == "pairs" else "JSON"
                        ),
                        "contains_content": False,
                    }
                    for field in fields
                ],
            }

        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for name, table in (
                ("attempts", PilotAttempt),
                ("events", PilotEvent),
                ("evaluations", PilotEvaluation),
            ):
                timestamp_column = table.started_at if name == "attempts" else table.created_at
                table_rows = session.scalars(
                    _pilot_export_query(table, timestamp_column, from_time, to_time, pilot_id)
                    .order_by(timestamp_column, table.id)
                    .limit(limit + 1)
                ).all()
                total += len(table_rows)
                if total > limit:
                    raise pilot_error("export_too_large", 413)
                values = [row_data(row) for row in table_rows]
                export_rows[name] = values
                summary["tables"][name] = {"rows": len(values)}
                write_table(
                    name,
                    values,
                    table.__tablename__,
                    {column.name: str(column.type) for column in table.__table__.columns},
                )
            pair_values = build_pair_export_rows(export_rows["evaluations"])
            total += len(pair_values)
            if total > limit:
                raise pilot_error("export_too_large", 413)
            export_rows["pairs"] = pair_values
            summary["tables"]["pairs"] = {"rows": len(pair_values)}
            write_table("pairs", pair_values, "pilot_evaluations.phase_projection")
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
        _pilot_export_query(model, timestamp, from_time, to_time, pilot_id)
        .order_by(timestamp, model.id)
        .limit(limit + 1)
    ).all()
    if len(rows) > limit:
        raise pilot_error("export_too_large", 413)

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
        raise pilot_error("not_found", 404)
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
        raise pilot_error("not_found", 404)
    if body.example_code != attempt.example_code or body.example_version != attempt.example_version:
        raise pilot_error("invalid_request", 422)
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
    auth_context: Annotated[tuple[object, User, UserSession], Depends(get_current_context)],
) -> dict[str, UUID]:
    if body.attempt_id is None:
        raise pilot_error("invalid_request", 422)
    application = session.scalar(
        select(Application).where(
            Application.id == application_id,
            Application.created_by == user.id,
        )
    )
    if application is None:
        raise pilot_error("not_found", 404)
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
            raise pilot_error("not_found", 404)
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
        raise pilot_error("not_found", 404)
    if attempt is not None and (
        body.example_code != attempt.example_code or body.example_version != attempt.example_version
    ):
        raise pilot_error("invalid_request", 422)
    if body.phase == "independent":
        prior = select(PilotEvaluation.id).where(
            PilotEvaluation.actor_user_id == user.id,
            PilotEvaluation.item_id == body.item_id,
            PilotEvaluation.diagnosis_id == body.diagnosis_id,
            PilotEvaluation.example_code == body.example_code,
            PilotEvaluation.example_version == body.example_version,
            PilotEvaluation.phase.in_(("shown", "after_view")),
        )
        prior = prior.where(
            PilotEvaluation.attempt_id == attempt.id
            if attempt is not None
            else PilotEvaluation.attempt_id.is_(None)
        )
        if session.scalar(prior.limit(1)) is not None:
            raise pilot_error("invalid_request", 422)
    pair_code = stable_pair_code(
        body.example_code, body.example_version, item.row_number, diagnosis.name
    )
    fingerprint = None
    shown: dict[str, object] = {}
    report = session.get(ApplicationAIResult, application_id)
    if body.phase in {"shown", "after_view"} and report is None:
        raise pilot_error("report_not_ready", 409)
    if report is not None:
        fingerprint = sha256(
            f"{report.saved_at.isoformat()}:{report.backend_revision}:{report.ai_revision}".encode()
        ).hexdigest()
        if body.phase in {"shown", "after_view"}:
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
        session_id=auth_context[2].id,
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
        backend_revision=(report.backend_revision if report is not None else None),
        ai_revision=(report.ai_revision if report is not None else None),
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
