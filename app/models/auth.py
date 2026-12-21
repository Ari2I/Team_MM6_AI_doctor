"""Локальные аккаунты и аудит ADR 0001; HTTP-поведение здесь не включается."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserRole(StrEnum):
    ADMIN = "admin"
    SECRETARY = "secretary"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("login ~ '^[a-z0-9._-]{3,64}$'", name="ck_users_login"),
        CheckConstraint("password_scheme = 'argon2id'", name="ck_users_password_scheme"),
        CheckConstraint(
            "NOT must_change_password OR temporary_password_expires_at IS NOT NULL",
            name="ck_users_temporary_password",
        ),
        CheckConstraint(
            "temporary_password_expires_at IS NULL OR "
            "temporary_password_expires_at > password_changed_at",
            name="ck_users_temporary_password_expiry",
        ),
        Index("uq_users_login_ci", func.lower(text("login")), unique=True),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    login: Mapped[str] = mapped_column(Text, unique=True)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", values_callable=lambda cls: [v.value for v in cls])
    )
    password_hash: Mapped[str] = mapped_column(Text)
    password_scheme: Mapped[str] = mapped_column(
        Text, default="argon2id", server_default="argon2id"
    )
    password_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    temporary_password_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    must_change_password: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        CheckConstraint("octet_length(token_hash) = 32", name="ck_sessions_token_hash"),
        CheckConstraint("octet_length(csrf_token_hash) = 32", name="ck_sessions_csrf_hash"),
        CheckConstraint(
            "idle_expires_at > created_at AND absolute_expires_at > created_at "
            "AND idle_expires_at <= absolute_expires_at AND last_seen_at >= created_at",
            name="ck_sessions_times",
        ),
        CheckConstraint("char_length(user_agent) <= 256", name="ck_sessions_user_agent"),
        Index(
            "ix_user_sessions_user_revoke_expiry", "user_id", "revoked_at", "absolute_expires_at"
        ),
        Index("ix_user_sessions_absolute_expiry", "absolute_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    csrf_token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(Text)
    created_ip: Mapped[str] = mapped_column(INET)
    user_agent: Mapped[str] = mapped_column(Text)


class AuthPreSession(Base):
    __tablename__ = "auth_pre_sessions"
    __table_args__ = (
        CheckConstraint("octet_length(token_hash) = 32", name="ck_pre_sessions_token_hash"),
        CheckConstraint("octet_length(csrf_token_hash) = 32", name="ck_pre_sessions_csrf_hash"),
        CheckConstraint("octet_length(ip_key) = 32", name="ck_pre_sessions_ip_key"),
        CheckConstraint("expires_at > created_at", name="ck_pre_sessions_expiry"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    csrf_token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ip_key: Mapped[bytes] = mapped_column(LargeBinary)


class AuthThrottle(Base):
    __tablename__ = "auth_throttles"
    __table_args__ = (
        UniqueConstraint("scope_type", "scope_key_hash", name="uq_auth_throttles_scope"),
        CheckConstraint("scope_type IN ('account', 'ip')", name="ck_auth_throttles_scope"),
        CheckConstraint("octet_length(scope_key_hash) = 32", name="ck_auth_throttles_key"),
        CheckConstraint("failure_count >= 0", name="ck_auth_throttles_count"),
        CheckConstraint("expires_at > window_started_at", name="ck_auth_throttles_expiry"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    scope_type: Mapped[str] = mapped_column(Text)
    scope_key_hash: Mapped[bytes] = mapped_column(LargeBinary)
    failure_count: Mapped[int] = mapped_column(default=0, server_default="0")
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


CAPABILITIES = (
    "test_data:write",
    "test_data:read",
    "test_data:export",
    "test_data:purge",
)


class UserCapability(Base):
    __tablename__ = "user_capabilities"
    __table_args__ = (
        CheckConstraint(f"capability IN {CAPABILITIES}", name="ck_user_capability_name"),
        UniqueConstraint("user_id", "capability", name="uq_user_capability"),
        Index("ix_user_capabilities_user", "user_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    capability: Mapped[str] = mapped_column(Text)
    granted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Frozen separately in the migration; runtime details schemas live in services/audit.py.
AUDIT_ACTIONS = (
    "login.success",
    "login.failure",
    "logout",
    "session.revoked",
    "session.revoke_all",
    "account.locked",
    "account.unlocked",
    "password.changed",
    "password.reset_requested",
    "password.reset_completed",
    "application.created",
    "application.viewed",
    "application.report_downloaded",
    "application.ai_report_viewed",
    "access.denied",
    "account.created",
    "account.disabled",
    "account.role_changed",
    "account.sessions_revoked",
    "ownership.assigned",
    "audit.retention_completed",
    "csrf.rejected",
    "session.expired",
    "audit.viewed",
    "audit.exported",
    "test_data.exported",
    "test_data.purged",
    "test_data.mode_changed",
)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(f"action IN {AUDIT_ACTIONS}", name="ck_audit_action"),
        CheckConstraint(
            "outcome IN ('success', 'failure', 'invalid_credentials', 'locked', "
            "'disabled', 'denied', 'expired')",
            name="ck_audit_outcome",
        ),
        CheckConstraint(
            "object_type IN ('user', 'session', 'application', 'audit', 'route')",
            name="ck_audit_object_type",
        ),
        CheckConstraint(
            "jsonb_typeof(details) = 'object' AND octet_length(details::text) <= 4096",
            name="ck_audit_details",
        ),
        CheckConstraint("char_length(user_agent) <= 256", name="ck_audit_user_agent"),
        Index("ix_audit_occurred", text("occurred_at DESC")),
        Index("ix_audit_actor_time", "actor_user_id", text("occurred_at DESC")),
        Index("ix_audit_action_time", "action", text("occurred_at DESC")),
        Index("ix_audit_object_time", "object_type", "object_id", text("occurred_at DESC")),
        {"postgresql_partition_by": "RANGE (occurred_at)"},
    )

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, server_default=func.clock_timestamp()
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    action: Mapped[str] = mapped_column(Text)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[UUID | None]
    outcome: Mapped[str] = mapped_column(Text)
    ip_address: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str] = mapped_column(Text, default="", server_default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    request_id: Mapped[UUID | None]


@event.listens_for(AuditEvent, "before_update")
@event.listens_for(AuditEvent, "before_delete")
@event.listens_for(User, "before_delete")
def deny_mutation(*args: Any) -> None:
    raise ValueError("Удаление пользователей и изменение аудита запрещены.")
