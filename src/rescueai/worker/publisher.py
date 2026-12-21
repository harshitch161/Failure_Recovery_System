"""Maps outbox events to Celery tasks."""

from celery import Celery

from rescueai.db.models import OutboxEvent
from rescueai.repositories.outbox import ANALYSIS_REQUESTED, EXECUTE_REQUESTED
from rescueai.worker.celery_app import ANALYZE_TASK, EXECUTE_TASK

TASK_FOR_EVENT = {EXECUTE_REQUESTED: EXECUTE_TASK, ANALYSIS_REQUESTED: ANALYZE_TASK}


class UnknownEventTypeError(ValueError):
    pass


class CeleryPublisher:
    def __init__(self, app: Celery) -> None:
        self._app = app

    def publish(self, event: OutboxEvent) -> None:
        task = TASK_FOR_EVENT.get(event.event_type)
        if task is None:
            raise UnknownEventTypeError(f"no task for outbox event type {event.event_type!r}")
        # The outbox id doubles as the Celery task id, so logs on both sides correlate.
        self._app.send_task(task, kwargs=dict(event.payload), task_id=str(event.id))
