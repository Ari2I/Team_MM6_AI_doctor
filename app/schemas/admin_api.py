"""Безопасные схемы admin API без hash, token и медицинского содержимого."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models import UserRole


class AdminUserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    role: UserRole
    temporary_password: str = Field(min_length=15, max_length=128)


class AdminUserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool | None = None
    role: UserRole | None = None

    @model_validator(mode="after")
    def has_change(self) -> "AdminUserPatch":
        if self.is_active is None and self.role is None:
            raise ValueError("Нужно указать изменение учётной записи.")
        return self


class AdminResetPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")

    temporary_password: str = Field(min_length=15, max_length=128)


class AdminUserView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    login: str
    role: UserRole
    is_active: bool
    must_change_password: bool
    created_at: datetime
    updated_at: datetime


class AdminUserPage(BaseModel):
    items: list[AdminUserView]
    next_cursor: str | None = None


class CapabilityChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: str = Field(min_length=1, max_length=64)


class CapabilityView(BaseModel):
    capability: str
    granted_by: UUID | None
    granted_at: datetime


class AuditEventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    occurred_at: datetime
    id: UUID
    actor_user_id: UUID | None
    action: str
    object_type: str
    object_id: UUID | None
    outcome: str
    ip_address: str | None
    user_agent: str
    details: dict[str, object]


class AuditEventPage(BaseModel):
    items: list[AuditEventView]
    next_cursor: str | None = None
