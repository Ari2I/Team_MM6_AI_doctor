from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.config import PilotDataSettings
from app.services.pilot_data import (
    MAX_TRACE_FIELD_NAMES,
    PIPELINE_STAGES,
    UX_EVENT_PAYLOAD_KEYS,
    PilotEventInput,
    participant_alias,
    record_pipeline_trace,
    stable_pair_code,
    validate_collection_mode,
)


def event(**changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "event_id": uuid4(),
        "attempt_id": uuid4(),
        "catalog_version": "ux.1",
        "event_name": "app.card_opened",
        "source": "frontend",
        "sequence_no": 1,
        "payload": {},
    }
    value.update(changes)
    return value


def test_collection_is_off_by_default() -> None:
    assert validate_collection_mode(PilotDataSettings()) == "off"


def test_metadata_requires_alias_secret() -> None:
    with pytest.raises(ValueError):
        PilotDataSettings(mode="metadata")


def test_collection_mode_accepts_documented_environment_name(monkeypatch) -> None:
    monkeypatch.setenv("TEST_DATA_COLLECTION_MODE", "metadata")
    monkeypatch.setenv("TEST_DATA_PARTICIPANT_ALIAS_SECRET", "x" * 32)
    assert PilotDataSettings().mode == "metadata"


def test_participant_alias_is_stable_and_pseudonymous() -> None:
    settings = PilotDataSettings(mode="metadata", participant_alias_secret=SecretStr("x" * 32))
    first = participant_alias("user-id", settings)
    assert first == participant_alias("user-id", settings)
    assert "user-id" not in first


def test_event_allowlist_rejects_unknown_name() -> None:
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(event(event_name="app.unknown"))


def test_event_rejects_content_fields() -> None:
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(event(payload={"diagnosis": "учебный"}))


def test_event_rejects_nested_content_fields() -> None:
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(event(payload={"details": {"quote": "text"}}))


def test_event_rejects_payload_key_outside_event_catalog() -> None:
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(event(payload={"route_name": "/secret"}))


def test_event_rejects_invalid_payload_value_types() -> None:
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(event(payload={"rating": 6}))
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(
            event(event_name="app.ai_report_opened", payload={"available": "yes"})
        )


def test_event_catalog_has_payload_schema_for_each_event() -> None:
    assert UX_EVENT_PAYLOAD_KEYS
    assert set(UX_EVENT_PAYLOAD_KEYS) == {
        "app.file_selected",
        "app.upload_started",
        "app.upload_succeeded",
        "app.upload_failed",
        "app.card_opened",
        "app.ai_report_opened",
        "app.review_opened",
        "app.review_submitted",
        "app.citation_opened",
        "app.source_clicked",
        "app.report_requested",
        "app.report_received",
        "app.cancelled",
        "app.completed",
        "app.retry_started",
        "app.notice_seen",
        "app.participation_confirmed",
        "app.participation_declined",
        "app.request_failed",
    }


def test_pipeline_catalog_contains_observed_external_stages() -> None:
    assert {"search_kr", "embeddings", "model_call", "check_evidence"}.issubset(PIPELINE_STAGES)


def test_pipeline_trace_preserves_safe_observability_fields() -> None:
    class CaptureSession:
        value = None

        def add(self, value: object) -> None:
            self.value = value

    session = CaptureSession()
    record_pipeline_trace(
        session,
        attempt_id=uuid4(),
        stage="model_call",
        status="completed",
        source="GigaChat",
        backend_revision="a" * 40,
        ai_revision="b" * 40,
        reference_version="grls:2026",
        duration_ms=150,
        token_count=42,
        sent_field_names=["schema_version", "items[].inn"],
    )
    assert session.value is not None
    assert session.value.source == "GigaChat"
    assert session.value.backend_revision == "a" * 40
    assert session.value.ai_revision == "b" * 40
    assert session.value.reference_version == "grls:2026"
    assert session.value.duration_ms == 150
    assert session.value.token_count == 42
    assert session.value.sent_field_names == ["schema_version", "items[].inn"]


def test_pipeline_trace_rejects_oversized_field_catalog() -> None:
    class CaptureSession:
        def add(self, value: object) -> None:
            raise AssertionError("Трасса не должна быть добавлена")

    with pytest.raises(ValueError):
        record_pipeline_trace(
            CaptureSession(),
            attempt_id=uuid4(),
            stage="model_call",
            status="completed",
            sent_field_names=["field"] * (MAX_TRACE_FIELD_NAMES + 1),
        )

    with pytest.raises(ValueError):
        record_pipeline_trace(
            CaptureSession(),
            attempt_id=uuid4(),
            stage="model_call",
            status="completed",
            sent_field_names=["x" * 65],
        )


def test_pair_code_is_stable_for_repeated_example_uploads() -> None:
    first = stable_pair_code("example", "1", 4, "Диагноз   учебный")
    repeated = stable_pair_code("example", "1", 4, "  диагноз учебный ")
    different_row = stable_pair_code("example", "1", 5, "Диагноз учебный")
    assert first == repeated
    assert first != different_row


def test_event_rejects_large_payload() -> None:
    with pytest.raises(ValidationError):
        PilotEventInput.model_validate(event(payload={"value": "x" * 1100}))
