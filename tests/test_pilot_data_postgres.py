"""Нагрузочная проверка записи metadata-событий в PostgreSQL."""

import os
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from app.models import AuditEvent, PilotAttempt, PilotEvent, PilotEventCatalog
from app.services.audit import write_pilot_admin_event
from tests.test_auth_schema_postgres import add_user

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


def test_pilot_migration_creates_tables_indexes_and_constraints(shared_auth_session) -> None:
    inspector = inspect(shared_auth_session.connection())
    tables = set(inspector.get_table_names())
    assert {
        "pilot_attempts",
        "pilot_events",
        "pilot_evaluations",
        "pilot_pipeline_traces",
        "user_capabilities",
        "pilot_event_catalog",
    }.issubset(tables)
    assert shared_auth_session.query(PilotEventCatalog).count() == 19
    assert {
        "ix_pilot_attempts_actor_started",
        "ix_pilot_events_attempt_sequence",
        "ix_pilot_events_created_at",
        "ix_pilot_evaluations_attempt_pair",
        "ix_pilot_traces_attempt_created",
        "ix_user_capabilities_user",
    }.issubset(
        {
            index["name"]
            for table in (
                "pilot_attempts",
                "pilot_events",
                "pilot_evaluations",
                "pilot_pipeline_traces",
                "user_capabilities",
            )
            for index in inspector.get_indexes(table)
        }
    )
    event_checks = {item["name"] for item in inspector.get_check_constraints("pilot_events")}
    event_foreign_keys = {
        item["name"]
        for item in inspector.get_foreign_keys("pilot_events")
        if item["name"] is not None
    }
    capability_checks = {
        item["name"] for item in inspector.get_check_constraints("user_capabilities")
    }
    assert "ck_pilot_event_payload_object" in event_checks
    assert "fk_pilot_event_catalog" in event_foreign_keys
    assert "ck_user_capability_name" in capability_checks


def test_pilot_audit_action_is_safe_and_allowlisted(shared_auth_session) -> None:
    user = add_user(shared_auth_session, "pilot.audit")
    write_pilot_admin_event(shared_auth_session, "test_data.exported", actor_user_id=user.id)
    shared_auth_session.flush()
    event = shared_auth_session.query(AuditEvent).one()
    assert event.action == "test_data.exported"
    assert event.details == {"schema_version": "pilot-audit.1"}
    assert "diagnosis" not in event.details
    assert "filename" not in event.details

    with shared_auth_session.begin_nested() as savepoint:
        with pytest.raises(DBAPIError):
            shared_auth_session.execute(
                text(
                    "INSERT INTO audit_events "
                    "(id, action, object_type, outcome, details) "
                    "VALUES (gen_random_uuid(), 'test_data.unknown', 'audit', 'success', '{}')"
                )
            )
        savepoint.rollback()


def test_pilot_event_batch_write_p95(shared_auth_session) -> None:
    user = add_user(shared_auth_session, "pilot.load")
    attempt = PilotAttempt(
        pilot_id="load-test",
        participant_alias="p-load",
        actor_user_id=user.id,
        example_code="synthetic-001",
        example_version="1",
    )
    shared_auth_session.add(attempt)
    shared_auth_session.flush()

    durations = []
    for batch in range(10):
        started = perf_counter()
        shared_auth_session.add_all(
            [
                PilotEvent(
                    event_id=uuid4(),
                    attempt_id=attempt.id,
                    actor_user_id=user.id,
                    catalog_version="ux.1",
                    event_name="app.card_opened",
                    source="frontend",
                    sequence_no=batch * 100 + index,
                    payload={},
                )
                for index in range(100)
            ]
        )
        shared_auth_session.flush()
        durations.append(perf_counter() - started)

    durations.sort()
    p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))]
    assert shared_auth_session.query(PilotEvent).filter_by(attempt_id=attempt.id).count() == 1000
    assert p95 < 2.0
