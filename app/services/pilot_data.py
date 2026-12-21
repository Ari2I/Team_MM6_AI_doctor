"""Проверка метаданных пилота до записи в отдельные таблицы."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.config import PilotDataSettings
from app.models import PilotPipelineTrace

UX_EVENT_PAYLOAD_KEYS: dict[str, frozenset[str]] = {
    "app.file_selected": frozenset(),
    "app.upload_started": frozenset(),
    "app.upload_succeeded": frozenset({"duration_ms"}),
    "app.upload_failed": frozenset({"error_code"}),
    "app.card_opened": frozenset({"application_id"}),
    "app.ai_report_opened": frozenset({"application_id", "available"}),
    "app.review_opened": frozenset({"item_row", "pair", "automatic"}),
    "app.review_submitted": frozenset({"item_check_id", "rating"}),
    "app.citation_opened": frozenset({"pair"}),
    "app.source_clicked": frozenset({"pair", "source", "copy"}),
    "app.report_requested": frozenset({"application_id"}),
    "app.report_received": frozenset({"duration_ms"}),
    "app.cancelled": frozenset(),
    "app.completed": frozenset({"level", "phase"}),
    "app.retry_started": frozenset({"target"}),
    "app.notice_seen": frozenset({"notice_version"}),
    "app.participation_confirmed": frozenset(),
    "app.participation_declined": frozenset(),
    "app.request_failed": frozenset({"error_code", "route_name", "status_class"}),
}
UX_EVENT_NAMES = frozenset(UX_EVENT_PAYLOAD_KEYS)
EVENT_STATUSES = frozenset({"started", "completed", "failed", "cancelled"})
EVENT_SOURCES = frozenset({"frontend", "backend"})
PIPELINE_STAGES = frozenset(
    {
        "parse",
        "validate",
        "normalize_to_mnn",
        "classify",
        "check_pair",
        "traffic_light",
        "generate_comment",
        "generate_summary",
        "ai_dispatch",
        "ai_response",
        "persist_result",
        "complete",
        "fallback",
        "error",
        "search_kr",
        "embeddings",
        "model_call",
        "check_evidence",
    }
)
MAX_TRACE_FIELD_NAMES = 32
MAX_TRACE_FIELD_NAME_LENGTH = 64
FORBIDDEN_METADATA_KEYS = frozenset(
    {
        "filename",
        "file_name",
        "diagnosis",
        "drug",
        "drug_name",
        "amount",
        "quote",
        "prompt",
        "response",
    }
)


def _contains_forbidden_key(value: object) -> bool:
    if isinstance(value, dict):
        return any(
            str(key).casefold() in FORBIDDEN_METADATA_KEYS or _contains_forbidden_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_forbidden_key(item) for item in value)
    return False


class PilotEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    attempt_id: UUID
    catalog_version: Literal["ux.1"]
    event_name: str = Field(min_length=1, max_length=64)
    source: Literal["frontend", "backend"]
    sequence_no: int = Field(ge=0, le=1000)
    status: str | None = Field(default=None, max_length=32)
    reason_code: str | None = Field(default=None, max_length=64)
    duration_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_name")
    @classmethod
    def event_is_allowed(cls, value: str) -> str:
        if value not in UX_EVENT_NAMES:
            raise ValueError("Недопустимое имя события пилота.")
        return value

    @field_validator("status")
    @classmethod
    def status_is_allowed(cls, value: str | None) -> str | None:
        if value is not None and value not in EVENT_STATUSES:
            raise ValueError("Недопустимый статус события пилота.")
        return value

    @field_validator("payload")
    @classmethod
    def payload_is_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 20:
            raise ValueError("Событие содержит слишком много полей.")
        try:
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raise ValueError("Поля события должны быть JSON-значениями.") from None
        if len(encoded.encode("utf-8")) > 1024:
            raise ValueError("Размер события превышает допустимый лимит.")
        if _contains_forbidden_key(value):
            raise ValueError("Событие содержит недопустимое содержимое.")
        return value

    @model_validator(mode="after")
    def payload_keys_are_allowlisted(self) -> PilotEventInput:
        allowed = UX_EVENT_PAYLOAD_KEYS[self.event_name]
        unknown = set(self.payload) - allowed
        if unknown:
            raise ValueError("Событие содержит недопустимое поле.")
        for key, value in self.payload.items():
            if key == "duration_ms" and (
                isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3_600_000
            ):
                raise ValueError("Длительность события имеет неверный формат.")
            if key == "rating" and (
                isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5
            ):
                raise ValueError("Оценка события имеет неверный формат.")
            if key in {"available", "automatic", "copy"} and not isinstance(value, bool):
                raise ValueError("Булево поле события имеет неверный формат.")
            if key in {"item_row", "pair", "source"} and not (
                isinstance(value, int)
                and not isinstance(value, bool)
                and 0 <= value <= 100_000
                or isinstance(value, str)
                and 1 <= len(value) <= 128
            ):
                raise ValueError("Идентификатор позиции события имеет неверный формат.")
            if key in {
                "application_id",
                "error_code",
                "item_check_id",
                "level",
                "notice_version",
                "phase",
                "reason_code",
                "route_name",
                "status_class",
                "target",
            } and (not isinstance(value, str) or not 1 <= len(value) <= 128):
                raise ValueError("Строковое поле события имеет неверный формат.")
        return self


def validate_collection_mode(settings: PilotDataSettings) -> str:
    """Вернуть режим, уже проверенный Pydantic-конфигурацией."""

    return settings.mode


def participant_alias(user_id: str, settings: PilotDataSettings) -> str:
    if settings.participant_alias_secret is None:
        raise ValueError("Псевдоним участника не настроен.")
    digest = hmac.new(
        settings.participant_alias_secret.get_secret_value().encode(),
        user_id.encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"p-{digest[:32]}"


def stable_pair_code(
    example_code: str, example_version: str, row_number: int, diagnosis_name: str
) -> str:
    normalized = re.sub(r"\s+", " ", diagnosis_name.strip().casefold())
    identity = f"{example_code}\x1f{example_version}\x1f{row_number}\x1f{normalized}"
    return "pair-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]


def record_pipeline_trace(
    session: Session,
    *,
    attempt_id: UUID,
    stage: str,
    status: str,
    application_id: UUID | None = None,
    analysis_run_id: UUID | None = None,
    error_code: str | None = None,
    backend_revision: str | None = None,
    ai_revision: str | None = None,
    reference_version: str | None = None,
    source: str | None = None,
    duration_ms: int | None = None,
    token_count: int | None = None,
    sent_field_names: list[str] | None = None,
) -> None:
    if stage not in PIPELINE_STAGES or status not in {"started", "completed", "fallback", "error"}:
        raise ValueError("Недопустимый этап или исход трассы пилота.")
    fields = sent_field_names or []
    if len(fields) > MAX_TRACE_FIELD_NAMES or any(
        not isinstance(field, str) or not 1 <= len(field) <= MAX_TRACE_FIELD_NAME_LENGTH
        for field in fields
    ):
        raise ValueError("Список внешних полей трассы превышает допустимый лимит.")
    if source is not None and len(source) > 128:
        raise ValueError("Источник трассы превышает допустимый лимит.")
    if backend_revision is not None and len(backend_revision) > 40:
        raise ValueError("Версия backend превышает допустимый лимит.")
    if ai_revision is not None and len(ai_revision) > 40:
        raise ValueError("Версия AI превышает допустимый лимит.")
    if reference_version is not None and len(reference_version) > 128:
        raise ValueError("Версия справочника превышает допустимый лимит.")
    if duration_ms is not None and not 0 <= duration_ms <= 3_600_000:
        raise ValueError("Длительность трассы превышает допустимый лимит.")
    if token_count is not None and not 0 <= token_count <= 10_000_000:
        raise ValueError("Число токенов трассы превышает допустимый лимит.")
    session.add(
        PilotPipelineTrace(
            attempt_id=attempt_id,
            application_id=application_id,
            analysis_run_id=analysis_run_id,
            catalog_version="pipeline.1",
            stage=stage,
            status=status,
            error_code=error_code,
            source=source,
            backend_revision=backend_revision,
            ai_revision=ai_revision,
            reference_version=reference_version,
            duration_ms=duration_ms,
            token_count=token_count,
            sent_field_names=fields,
        )
    )
