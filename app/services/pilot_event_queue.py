"""Ограниченная очередь асинхронной записи UX-событий."""

from __future__ import annotations

from dataclasses import dataclass
from queue import Full, Queue
from threading import Lock, Thread
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.models import PilotEvent


@dataclass(frozen=True)
class EventBatch:
    actor_user_id: UUID
    events: tuple[dict[str, Any], ...]


def persist_event_batch(session: Session, batch: EventBatch) -> int:
    keys = [(event["attempt_id"], event["event_id"]) for event in batch.events]
    existing = set(
        session.execute(
            select(PilotEvent.attempt_id, PilotEvent.event_id).where(
                tuple_(PilotEvent.attempt_id, PilotEvent.event_id).in_(keys)
            )
        ).all()
    )
    seen = set(existing)
    rows = []
    for event in batch.events:
        key = (event["attempt_id"], event["event_id"])
        if key in seen:
            continue
        seen.add(key)
        rows.append(PilotEvent(**event, actor_user_id=batch.actor_user_id))
    session.add_all(rows)
    session.commit()
    return len(rows)


class PilotEventQueue:
    def __init__(self, maxsize: int = 1000) -> None:
        self._queue: Queue[EventBatch] = Queue(maxsize=maxsize)
        self._lock = Lock()
        self._started = False
        self.dropped_batches = 0

    def _start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            Thread(target=self._run, name="pilot-event-writer", daemon=True).start()

    def enqueue(self, batch: EventBatch) -> None:
        self._start()
        try:
            self._queue.put_nowait(batch)
        except Full:
            self.dropped_batches += 1
            raise

    def _run(self) -> None:
        from app.db.session import SessionLocal

        while True:
            batch = self._queue.get()
            try:
                with SessionLocal() as session:
                    persist_event_batch(session, batch)
            except Exception:
                # The queue is telemetry-only. A failed batch is counted and does
                # not affect the analysis request that already returned.
                self.dropped_batches += 1
            finally:
                self._queue.task_done()


_QUEUE = PilotEventQueue()


def get_pilot_event_queue() -> PilotEventQueue:
    return _QUEUE
