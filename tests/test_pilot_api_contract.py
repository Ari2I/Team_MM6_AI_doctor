from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.auth import application_user
from app.api.pilot import get_session
from app.config import PilotDataSettings, get_test_data_settings
from app.main import create_app


def test_pilot_is_disabled_by_default() -> None:
    application = create_app()
    application.dependency_overrides[get_test_data_settings] = lambda: PilotDataSettings()
    application.dependency_overrides[get_session] = lambda: None
    with TestClient(application) as client:
        config = client.get("/pilot/config")
        attempt = client.post(
            "/pilot/attempts",
            json={"pilot_id": "p", "example_code": "e", "example_version": "1"},
        )
    assert config.status_code == 200
    assert config.json()["enabled"] is False
    assert config.json()["retention_days"] == 30
    assert attempt.status_code == 404
    assert attempt.json()["errors"][0]["code"] == "collection_disabled"


def test_metadata_pilot_requires_authenticated_user_and_capability() -> None:
    application = create_app()
    application.dependency_overrides[get_test_data_settings] = lambda: PilotDataSettings(
        mode="metadata", participant_alias_secret=SecretStr("x" * 32)
    )
    application.dependency_overrides[get_session] = lambda: None
    application.dependency_overrides[application_user] = lambda: None
    with TestClient(application) as client:
        response = client.post("/pilot/events", json={"events": []})
    assert response.status_code == 403
    assert response.json()["errors"][0]["code"] == "forbidden"
