"""HTTP-оркестрация загрузки и просмотра заявок."""

from __future__ import annotations

import logging
from collections.abc import Callable, Coroutine, Iterator
from decimal import Decimal
from time import monotonic
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app.api.auth import application_secretary, application_user, check_application_upload
from app.config import (
    CATEGORY_LABELS,
    DISCLAIMER,
    AISettings,
    get_access_settings,
    get_test_data_settings,
    get_validation_settings,
)
from app.models import (
    Application,
    ApplicationAIResult,
    ApplicationDiagnosis,
    ApplicationItem,
    ApplicationStatus,
    ItemCheck,
    PilotAttempt,
    ReferenceVersion,
    User,
    ValidationIssue,
)
from app.schemas.ai_report import AIReport
from app.schemas.application_api import (
    APIErrors,
    APIIssue,
    ApplicationCard,
    ApplicationDetails,
    ApplicationListEntry,
    CheckDetails,
    ItemDetails,
)
from app.services.ai_reports import AIReportError, read_ai_report
from app.services.analysis import analyze_application
from app.services.application_access import (
    application_not_found,
    auth_mode_accounts,
    load_owned_application,
    record_denied,
)
from app.services.audit import AuditUnavailable, write_application_event
from app.services.excel_parser import ExcelParseError, parse_excel
from app.services.integration_upload import IntegrationUploadError, application_from_ai_workbook
from app.services.pilot_data import record_pipeline_trace
from app.services.presentation import humanize_warning_text
from app.services.report import build_report
from app.services.validator import validate_file, validate_parse_result


class ApplicationRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        if "POST" not in self.methods:
            return handler

        async def upload(request: Request) -> Response:
            # FastAPI читает multipart раньше Depends. После загрузки application_secretary
            # повторно проверяет, что сессия и права ещё действуют.
            if auth_mode_accounts():
                await run_in_threadpool(check_application_upload, request)
            return await handler(request)

        return upload


router = APIRouter(prefix="/applications", tags=["applications"], route_class=ApplicationRoute)
logger = logging.getLogger(__name__)


def require_application_list() -> None:
    if not auth_mode_accounts() and not get_access_settings().enable_application_list:
        raise HTTPException(status_code=404, detail="Страница не найдена.")


def get_session() -> Iterator[Session]:
    from app.db.session import SessionLocal

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _error(code: str, message: str) -> JSONResponse:
    body = APIErrors(errors=[APIIssue(level="critical", code=code, message=message)]).model_dump(
        mode="json"
    )
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content=body)


def _audit_unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content=APIErrors(
            errors=[
                APIIssue(
                    level="critical",
                    code="audit_unavailable",
                    message="Сервис временно недоступен. Повторите попытку позже.",
                )
            ]
        ).model_dump(mode="json"),
    )


def _issues_response(issues: list[object]) -> JSONResponse:
    body = APIErrors(errors=[APIIssue.model_validate(issue) for issue in issues]).model_dump(
        mode="json"
    )
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content=body)


def _unique_diagnoses(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        clean = value.strip()
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            result.append(clean)
    return result


def _load_application(
    session: Session, application_id: UUID, user: User | None = None
) -> Application | None:
    if user is not None:
        return load_owned_application(session, application_id, user)
    return session.scalar(
        select(Application)
        .options(
            selectinload(Application.diagnoses),
            selectinload(Application.items)
            .selectinload(ApplicationItem.item_checks)
            .selectinload(ItemCheck.diagnosis),
            selectinload(Application.validation_issues),
        )
        .where(Application.id == application_id)
    )


def _card(application: Application, session: Session | None = None) -> ApplicationCard:
    items = []
    for item in sorted(application.items, key=lambda value: value.row_number):
        checks = [
            CheckDetails(
                item_id=getattr(item, "id", None),
                diagnosis_id=getattr(check, "diagnosis_id", None),
                diagnosis=check.diagnosis.name,
                category=check.category,
                category_label=CATEGORY_LABELS.get(check.category.value)
                if check.category
                else None,
                source=check.source,
                reference_version=check.reference_version,
                comment=humanize_warning_text(check.comment),
                needs_review=check.needs_review,
                review_reason=check.review_reason,
            )
            for check in item.item_checks
        ]
        items.append(
            ItemDetails(
                row_number=item.row_number,
                drug_name=item.drug_name,
                mnn=item.mnn,
                match_confidence=item.match_confidence,
                amount=(
                    item.amount.quantize(Decimal("0.01"))
                    if item.amount is not None and item.amount.as_tuple().exponent > -2
                    else item.amount
                ),
                checks=checks,
            )
        )
    details = ApplicationDetails.model_validate(application)
    details.warning_message = humanize_warning_text(details.warning_message)
    versions = {
        check.reference_version
        for item in items
        for check in item.checks
        if check.reference_version
    }
    if session is not None and len(versions) == 1:
        if next(iter(versions)).startswith("grls:"):
            details.reference_name = "ГРЛС и клинические рекомендации"
            details.reference_is_synthetic = False
        else:
            reference = session.scalar(
                select(ReferenceVersion).where(ReferenceVersion.version.in_(versions))
            )
            if reference is not None:
                details.reference_name = reference.name
                details.reference_is_synthetic = reference.is_synthetic
    return ApplicationCard(
        application=details,
        disclaimer=DISCLAIMER,
        diagnoses=[diagnosis.name for diagnosis in application.diagnoses],
        items=items,
        issues=[APIIssue.model_validate(issue) for issue in application.validation_issues],
    )


@router.post(
    "",
    response_model=ApplicationCard,
    status_code=status.HTTP_201_CREATED,
    summary="Загрузить и проанализировать заявку",
    description="Принять XLSX-заявку, проверить её и вернуть сохранённую карточку анализа. "
    "В сетевом режиме книга содержит листы «Заявка», «Диагнозы», «Покупки» и «Связи».",
    responses={422: {"model": APIErrors, "description": "Ошибки файла или полей заявки"}},
)
def create_application(
    file: Annotated[UploadFile, File(description="Файл заявки XLSX")],
    session: Annotated[Session, Depends(get_session)],
    diagnoses: Annotated[
        list[str] | None,
        Form(
            description="Диагнозы для технических режимов template/offline",
            examples=[["Учебный диагноз 01"]],
        ),
    ] = None,
    age_group: Annotated[
        str | None,
        Form(description="Возрастная группа adult/child для технических режимов template/offline"),
    ] = None,
    attempt_id: Annotated[
        UUID | None,
        Form(description="Идентификатор попытки пилотного тестирования"),
    ] = None,
    user: Annotated[User | None, Depends(application_secretary)] = None,
) -> ApplicationCard | JSONResponse:
    started = monotonic()
    pilot_attempt = None
    if get_test_data_settings().mode == "metadata":
        if user is None or attempt_id is None:
            return _error("pilot_attempt_required", "Не удалось определить попытку тестирования.")
        pilot_attempt = session.scalar(
            select(PilotAttempt).where(
                PilotAttempt.id == attempt_id,
                PilotAttempt.actor_user_id == user.id,
            )
        )
        if pilot_attempt is None:
            return JSONResponse(status_code=404, content=application_not_found())

    def pilot_trace(
        stage: str,
        trace_status: str,
        error_code: str | None = None,
        commit: bool = False,
    ) -> None:
        if pilot_attempt is None:
            return
        try:
            record_pipeline_trace(
                session,
                attempt_id=pilot_attempt.id,
                analysis_run_id=pilot_attempt.analysis_run_id,
                stage=stage,
                status=trace_status,
                error_code=error_code,
            )
            if commit:
                session.commit()
        except Exception:
            session.rollback()

    pilot_trace("parse", "started")
    if age_group not in {None, "", "adult", "child"}:
        pilot_trace("parse", "error", "invalid_age_group", commit=True)
        file.file.close()
        return _error("invalid_age_group", "Выберите возрастную группу: взрослые или дети.")
    settings = get_validation_settings()
    file_report = validate_file(file.filename or "", file.size or 0)
    if not file_report.is_valid:
        pilot_trace("parse", "error", "invalid_file", commit=True)
        file.file.close()
        return _issues_response(file_report.issues)
    try:
        content = file.file.read(settings.max_excel_size_bytes + 1)
        if len(content) > settings.max_excel_size_bytes:
            pilot_trace("parse", "error", "file_too_large", commit=True)
            return _error("file_too_large", "Размер файла превышает допустимый лимит.")
        application = application_from_ai_workbook(
            content,
            filename=file.filename or "application.xlsx",
            mode=AISettings().mode,
            diagnoses=diagnoses,
            age_group=age_group or None,
        )
        if application is None:
            parsed = parse_excel(content)
    except IntegrationUploadError as error:
        pilot_trace("parse", "error", "parse_issue", commit=True)
        return _error("parse_issue", str(error))
    except ExcelParseError:
        pilot_trace("parse", "error", "invalid_excel", commit=True)
        return _error(
            "invalid_excel", "Не удалось прочитать файл Excel. Передайте исправный файл XLSX."
        )
    finally:
        file.file.close()

    pilot_trace("parse", "completed")

    if application is None:
        diagnoses = diagnoses or []
        pilot_trace("validate", "started")
        report = validate_parse_result(parsed, diagnoses)
        if not report.is_valid:
            pilot_trace("validate", "error", "validation_failed", commit=True)
            return _issues_response(report.issues)

        application = Application(
            filename=file.filename or "application.xlsx",
            status=ApplicationStatus.PARSED,
            age_group=age_group or None,
            created_by=user.id if user is not None else None,
        )
        application.diagnoses = [
            ApplicationDiagnosis(name=name)
            for name in _unique_diagnoses(
                [*(item.diagnosis for item in parsed.items if item.diagnosis), *diagnoses]
            )
        ]
        canonical_diagnoses = {row.name.casefold(): row.name for row in application.diagnoses}
        application.items = [
            ApplicationItem(
                row_number=item.row_number,
                drug_name=item.drug_name,
                diagnosis=canonical_diagnoses[item.diagnosis.strip().casefold()]
                if item.diagnosis
                else None,
                dosage=item.dosage,
                quantity=item.quantity,
                amount=item.amount,
            )
            for item in parsed.items
        ]
        application.validation_issues = [
            ValidationIssue(
                level=issue.level,
                code=issue.code.value,
                message=issue.message,
                row=issue.row,
                column=issue.column,
            )
            for issue in report.issues
        ]
        pilot_trace("validate", "completed")
    else:
        pilot_trace("validate", "completed")
    if user is not None:
        application.created_by = user.id
    session.add(application)
    try:
        session.flush()
        if pilot_attempt is not None:
            pilot_attempt.application_id = application.id
            pilot_attempt.analysis_run_id = application.analysis_run_id
        if user is not None:
            write_application_event(
                session, "application.created", application.id, actor_user_id=user.id
            )
        session.commit()
    except Exception:
        session.rollback()
        return JSONResponse(
            status_code=503,
            content=APIErrors(
                errors=[
                    APIIssue(
                        level="critical",
                        code="audit_unavailable",
                        message="Сервис временно недоступен. Повторите попытку позже.",
                    )
                ]
            ).model_dump(mode="json"),
        )
    application = analyze_application(
        session, application.id, pilot_attempt_id=pilot_attempt.id if pilot_attempt else None
    )
    if pilot_attempt is not None:
        pilot_attempt.analysis_run_id = application.analysis_run_id
        pilot_attempt.finished_at = application.updated_at
        pilot_attempt.outcome = application.status.value
        session.commit()
    logger.info(
        "application_id=%s status=%s processing_seconds=%.3f",
        application.id,
        application.status.value,
        monotonic() - started,
    )
    session.expire_all()
    loaded = _load_application(session, application.id, user)
    assert loaded is not None
    return _card(loaded, session)


@router.get(
    "",
    response_model=list[ApplicationListEntry],
    summary="Получить список заявок",
    dependencies=[Depends(require_application_list)],
    description="Заявки по убыванию времени создания с пагинацией limit/offset.",
    responses={422: {"model": APIErrors, "description": "Недопустимые параметры страницы"}},
)
def list_applications(
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User | None, Depends(application_secretary)] = None,
    limit: int = Query(20, ge=1, le=100, description="Размер страницы", examples=[20]),
    offset: int = Query(0, ge=0, description="Смещение", examples=[0]),
) -> list[ApplicationListEntry]:
    query = select(Application)
    if user is not None:
        query = query.where(Application.created_by == user.id)
    applications = session.scalars(
        query.order_by(Application.created_at.desc(), Application.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [ApplicationListEntry.model_validate(application) for application in applications]


@router.get(
    "/{application_id}",
    response_model=ApplicationCard,
    summary="Получить карточку заявки",
    description="Сохранённая карточка со строками, проверками пар и замечаниями валидатора.",
    responses={
        404: {"model": APIErrors, "description": "Заявка не найдена"},
        422: {"model": APIErrors, "description": "Недопустимый идентификатор"},
    },
)
def get_application(
    application_id: UUID,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User | None, Depends(application_user)] = None,
) -> ApplicationCard | JSONResponse:
    application = _load_application(session, application_id, user)
    if application is None:
        if user is not None:
            try:
                record_denied(user, "applications.card", application_id)
            except AuditUnavailable:
                return _audit_unavailable()
        return JSONResponse(status_code=404, content=application_not_found())
    if user is not None:
        try:
            write_application_event(
                session, "application.viewed", application_id, actor_user_id=user.id
            )
            session.commit()
        except Exception:
            session.rollback()
            return _audit_unavailable()
    return _card(application, session)


@router.get(
    "/{application_id}/ai-report",
    response_model=AIReport,
    summary="Прочитать сохранённый ИИ-отчёт",
    responses={
        404: {"model": APIErrors, "description": "Заявка не найдена"},
        409: {"model": APIErrors, "description": "Сохранённый ИИ-отчёт отсутствует"},
        422: {"model": APIErrors, "description": "Недопустимый идентификатор"},
    },
)
def get_ai_report(
    application_id: UUID,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User | None, Depends(application_user)] = None,
) -> AIReport | JSONResponse:
    if user is None:
        application = session.get(Application, application_id)
    else:
        application = session.scalar(
            select(Application.id).where(
                Application.id == application_id, Application.created_by == user.id
            )
        )
    if application is None:
        if user is not None:
            try:
                record_denied(user, "applications.ai_report", application_id)
            except AuditUnavailable:
                return _audit_unavailable()
        code, message, status_code = "not_found", "Заявка не найдена.", 404
    else:
        stored = session.get(ApplicationAIResult, application_id)
        if stored is not None:
            try:
                report = read_ai_report(stored)
                if user is not None:
                    write_application_event(
                        session,
                        "application.ai_report_viewed",
                        application_id,
                        actor_user_id=user.id,
                    )
                    session.commit()
                return report
            except AIReportError:
                raise HTTPException(status_code=500) from None
            except Exception:
                session.rollback()
                return _audit_unavailable()
        code, message, status_code = (
            "report_not_ready",
            "Сохранённый ИИ-отчёт пока недоступен.",
            409,
        )
    return JSONResponse(
        status_code=status_code,
        content=APIErrors(
            errors=[APIIssue(level="critical", code=code, message=message)]
        ).model_dump(mode="json"),
    )


@router.get(
    "/{application_id}/report.xlsx",
    response_class=Response,
    summary="Скачать отчёт по заявке в Excel",
    responses={
        200: {
            "content": {
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                }
            }
        },
        404: {"model": APIErrors, "description": "Заявка не найдена"},
        409: {"model": APIErrors, "description": "Анализ заявки не завершён"},
    },
)
def get_application_report(
    application_id: UUID,
    session: Annotated[Session, Depends(get_session)],
    user: Annotated[User | None, Depends(application_user)] = None,
) -> Response:
    application = _load_application(session, application_id, user)
    if application is None:
        if user is not None:
            try:
                record_denied(user, "applications.report", application_id)
            except AuditUnavailable:
                return _audit_unavailable()
        code, message, status_code = "not_found", "Заявка не найдена.", 404
    elif application.status != ApplicationStatus.ANALYZED:
        code, message, status_code = (
            "report_not_ready",
            "Отчёт доступен только после завершения анализа заявки.",
            409,
        )
    else:
        try:
            if user is not None:
                write_application_event(
                    session,
                    "application.report_downloaded",
                    application_id,
                    actor_user_id=user.id,
                )
                session.commit()
            body = build_report(_card(application, session))
        except Exception:
            session.rollback()
            return _audit_unavailable()
        return Response(
            content=body,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="application-{application_id}.xlsx"'
            },
        )
    return JSONResponse(
        status_code=status_code,
        content=APIErrors(
            errors=[APIIssue(level="critical", code=code, message=message)]
        ).model_dump(mode="json"),
    )
