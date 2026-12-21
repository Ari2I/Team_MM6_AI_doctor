from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.config import PilotDataSettings
from app.services.pilot_data import (
    PIPELINE_STAGES,
    PilotEventInput,
    participant_alias,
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


def test_participant_alias_is_stable_and_pseudonymous() -> None:
    settings = PilotDataSettings(
        mode="metadata", participant_alias_secret=SecretStr("x" * 32)
    )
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


def test_pipeline_catalog_contains_observed_external_stages() -> None:
    assert {"search_kr", "embeddings", "model_call", "check_evidence"}.issubset(
        PIPELINE_STAGES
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


