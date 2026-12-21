from queue import Full
from uuid import uuid4

import pytest

from app.services.pilot_event_queue import EventBatch, PilotEventQueue


def test_event_queue_is_bounded_and_counts_drops() -> None:
    queue = PilotEventQueue(maxsize=1)
    queue._start = lambda: None
    batch = EventBatch(actor_user_id=uuid4(), events=tuple())
    queue.enqueue(batch)
    with pytest.raises(Full):
        queue.enqueue(batch)
    assert queue.dropped_batches == 1
