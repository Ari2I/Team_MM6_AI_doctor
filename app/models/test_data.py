"""Метаданные пилотного тестирования без содержимого заявок."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PilotAttempt(Base):
    __tablename__ = "pilot_attempts"
    __table_args__ = (
        CheckConstraint("char_length(example_code) <= 128", name="ck_pilot_attempt_example_code"),
        CheckConstraint(
            "char_length(example_version) <= 64", name="ck_pilot_attempt_example_version"
        ),
        CheckConstraint("char_length(outcome) <= 32", name="ck_pilot_attempt_outcome"),
        Index("ix_pilot_attempts_actor_started", "actor_user_id", "started_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pilot_id: Mapped[str] = mapped_column(String(128))
    participant_alias: Mapped[str] = mapped_column(String(128))
    session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user_sessions.id", ondelete="SET NULL")
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    example_code: Mapped[str] = mapped_column(String(128))
    example_version: Mapped[str] = mapped_column(String(64))
    retry_of: Mapped[UUID | None] = mapped_column(
        ForeignKey("pilot_attempts.id", ondelete="SET NULL")
    )
    application_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL")
    )
    analysis_run_id: Mapped[UUID | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))


class PilotEvent(Base):
    __tablename__ = "pilot_events"
    __table_args__ = (
        UniqueConstraint("attempt_id", "event_id", name="uq_pilot_events_attempt_event"),
        ForeignKeyConstraint(
            ["catalog_version", "event_name"],
            ["pilot_event_catalog.catalog_version", "pilot_event_catalog.event_name"],
            name="fk_pilot_event_catalog",
        ),
        CheckConstraint("char_length(event_name) <= 64", name="ck_pilot_event_name"),
        CheckConstraint("char_length(source) <= 32", name="ck_pilot_event_source"),
        Index("ix_pilot_events_attempt_sequence", "attempt_id", "sequence_no"),
        Index("ix_pilot_events_created_at", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    event_id: Mapped[UUID] = mapped_column(default=uuid4)
    attempt_id: Mapped[UUID] = mapped_column(ForeignKey("pilot_attempts.id", ondelete="CASCADE"))
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    catalog_version: Mapped[str] = mapped_column(String(16))
    event_name: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32))
    sequence_no: Mapped[int] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(String(32))
    reason_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int | None]
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PilotPipelineTrace(Base):
    __tablename__ = "pilot_pipeline_traces"
    __table_args__ = (
        CheckConstraint("char_length(stage) <= 64", name="ck_pilot_trace_stage"),
        CheckConstraint(
            "status IN ('started', 'completed', 'fallback', 'error')", name="ck_pilot_trace_status"
        ),
        Index("ix_pilot_traces_attempt_created", "attempt_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    trace_id: Mapped[UUID] = mapped_column(default=uuid4)
    attempt_id: Mapped[UUID] = mapped_column(ForeignKey("pilot_attempts.id", ondelete="CASCADE"))
    application_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL")
    )
    item_check_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("item_checks.id", ondelete="SET NULL")
    )
    catalog_version: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    duration_ms: Mapped[int | None]
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    backend_revision: Mapped[str | None] = mapped_column(String(40))
    ai_revision: Mapped[str | None] = mapped_column(String(40))
    reference_version: Mapped[str | None] = mapped_column(String(128))
    analysis_run_id: Mapped[UUID | None]
    needs_review: Mapped[bool | None]
    review_reason: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str | None] = mapped_column(String(128))
    category: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    sent_field_names: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    token_count: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PilotTaskFeedback(Base):
    __tablename__ = "pilot_task_feedback"
    __table_args__ = (
        CheckConstraint(
            "rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_pilot_feedback_rating"
        ),
        Index("ix_pilot_feedback_attempt_created", "attempt_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    attempt_id: Mapped[UUID] = mapped_column(ForeignKey("pilot_attempts.id", ondelete="CASCADE"))
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    example_code: Mapped[str] = mapped_column(String(128))
    example_version: Mapped[str] = mapped_column(String(64))
    helped: Mapped[str | None] = mapped_column(String(32))
    completion_stage: Mapped[str | None] = mapped_column(String(64))
    rating: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PilotEventCatalog(Base):
    __tablename__ = "pilot_event_catalog"
    __table_args__ = (
        CheckConstraint("char_length(catalog_version) <= 16", name="ck_pilot_catalog_version"),
        CheckConstraint("char_length(event_name) <= 64", name="ck_pilot_catalog_event_name"),
        CheckConstraint(
            "jsonb_typeof(allowed_payload_keys) = 'array'", name="ck_pilot_catalog_keys"
        ),
    )

    catalog_version: Mapped[str] = mapped_column(String(16), primary_key=True)
    event_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(256))
    allowed_payload_keys: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )


class PilotEvaluation(Base):
    __tablename__ = "pilot_evaluations"
    __table_args__ = (
        CheckConstraint("char_length(phase) <= 32", name="ck_pilot_evaluation_phase"),
        CheckConstraint(
            "rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_pilot_evaluation_rating"
        ),
        CheckConstraint("char_length(reason_code) <= 64", name="ck_pilot_evaluation_reason"),
        Index("ix_pilot_evaluations_attempt_pair", "attempt_id", "pair_code"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    attempt_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pilot_attempts.id", ondelete="SET NULL")
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    session_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("user_sessions.id", ondelete="SET NULL")
    )
    example_code: Mapped[str] = mapped_column(String(128))
    example_version: Mapped[str] = mapped_column(String(64))
    pair_code: Mapped[str] = mapped_column(String(128))
    item_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("application_items.id", ondelete="SET NULL")
    )
    diagnosis_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("application_diagnoses.id", ondelete="SET NULL")
    )
    item_check_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("item_checks.id", ondelete="SET NULL")
    )
    result_fingerprint: Mapped[str | None] = mapped_column(String(64))
    phase: Mapped[str] = mapped_column(String(32))
    category: Mapped[str | None] = mapped_column(String(32))
    shown_category: Mapped[str | None] = mapped_column(String(32))
    ai_rule_category: Mapped[str | None] = mapped_column(String(32))
    ai_proposed_category: Mapped[str | None] = mapped_column(String(32))
    classification_basis: Mapped[str | None] = mapped_column(String(32))
    conflict: Mapped[bool | None]
    evidence_status: Mapped[str | None] = mapped_column(String(32))
    review_required: Mapped[bool | None]
    empty_category_reason: Mapped[str | None] = mapped_column(String(64))
    generation_mode: Mapped[str | None] = mapped_column(String(32))
    backend_revision: Mapped[str | None] = mapped_column(String(40))
    ai_revision: Mapped[str | None] = mapped_column(String(40))
    reference_version: Mapped[str | None] = mapped_column(String(128))
    seen_before: Mapped[bool | None]
    rating: Mapped[int | None]
    reason_code: Mapped[str | None] = mapped_column(String(64))
    a_citation_explicit: Mapped[str | None] = mapped_column(String(32))
    helped: Mapped[str | None] = mapped_column(String(32))
    completion_stage: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
