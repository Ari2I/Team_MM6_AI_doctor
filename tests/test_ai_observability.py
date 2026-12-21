from app.services.application_ai import _field_names


def test_observability_keeps_field_names_without_payload_values() -> None:
    value = {
        "schema_version": "integration-request.1",
        "purchases": [{"item_id": "secret-id", "name": "Канарейка"}],
        "diagnoses": [{"diagnosis_id": "secret-diagnosis", "name": "Канарейка"}],
    }
    names = _field_names(value)
    assert "purchases[].name" in names
    assert "diagnoses[].diagnosis_id" in names
    assert "Канарейка" not in names
    assert "secret-id" not in names
