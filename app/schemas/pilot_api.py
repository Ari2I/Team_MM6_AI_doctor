"""Контракты API метаданных пилота."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.services.pilot_data import PilotEventInput


class PilotAttemptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pilot_id: str = Field(min_length=1, max_length=128)
    example_code: str = Field(min_length=1, max_length=128)
    example_version: str = Field(min_length=1, max_length=64)
    retry_of: UUID | None = None


class PilotAttemptView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    pilot_id: str
    example_code: str
    example_version: str
    retry_of: UUID | None


class PilotEventBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[PilotEventInput] = Field(min_length=1, max_length=50)


class PilotEvaluationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: UUID | None = None
    example_code: str = Field(min_length=1, max_length=128)
    example_version: str = Field(min_length=1, max_length=64)
    pair_code: str = Field(min_length=1, max_length=128)
    item_id: UUID
    diagnosis_id: UUID
    phase: str = Field(pattern="^(independent|shown|after_view)$")
    category: str | None = Field(default=None, max_length=32)
    seen_before: bool | None = None
    rating: int | None = Field(default=None, ge=1, le=5)
    reason_code: str | None = Field(default=None, max_length=64)
    a_citation_explicit: str | None = Field(default=None, pattern="^(yes|no|unknown)$")
    helped: str | None = Field(default=None, max_length=32)
    completion_stage: str | None = Field(default=None, max_length=64)


class PilotTaskFeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: UUID
    example_code: str = Field(min_length=1, max_length=128)
    example_version: str = Field(min_length=1, max_length=64)
    helped: str | None = Field(default=None, max_length=32)
    completion_stage: str | None = Field(default=None, max_length=64)
    rating: int | None = Field(default=None, ge=1, le=5)


class PilotPurgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    before: datetime | None = None


class PilotConfigView(BaseModel):
    enabled: bool
    catalog_version: str
    notice_version: str
    retention_days: int
