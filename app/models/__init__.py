"""Все модели импортируются здесь для регистрации метаданных Alembic."""

from app.db.base import Base
from app.models.ai_result import ApplicationAIHistory, ApplicationAIResult
from app.models.application import (
    Application,
    ApplicationDiagnosis,
    ApplicationItem,
    ItemCheck,
    ValidationIssue,
)
from app.models.auth import (
    AuditEvent,
    AuthPreSession,
    AuthThrottle,
    User,
    UserCapability,
    UserRole,
    UserSession,
)
from app.models.enums import ApplicationStatus, DrugCategory, ReviewReason, TrafficLight
from app.models.reference import ReferenceDiagnosis, ReferenceDrug, ReferenceRule, ReferenceVersion
from app.models.test_data import (
    PilotAttempt,
    PilotEvaluation,
    PilotEvent,
    PilotEventCatalog,
    PilotPipelineTrace,
    PilotTaskFeedback,
)

__all__ = [
    "AuditEvent",
    "AuthPreSession",
    "AuthThrottle",
    "User",
    "UserRole",
    "UserCapability",
    "UserSession",
    "Application",
    "ApplicationAIResult",
    "ApplicationAIHistory",
    "ApplicationDiagnosis",
    "ApplicationItem",
    "ItemCheck",
    "ApplicationStatus",
    "Base",
    "DrugCategory",
    "ReviewReason",
    "TrafficLight",
    "ValidationIssue",
    "ReferenceVersion",
    "ReferenceDrug",
    "ReferenceDiagnosis",
    "ReferenceRule",
    "PilotAttempt",
    "PilotEvent",
    "PilotEvaluation",
    "PilotPipelineTrace",
    "PilotTaskFeedback",
    "PilotEventCatalog",
]
