"""Нагрузочная проверка записи metadata-событий в PostgreSQL."""

import os
from time import perf_counter
from uuid import uuid4

import pytest

from app.models import PilotAttempt, PilotEvent
from tests.test_auth_schema_postgres import add_user

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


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
