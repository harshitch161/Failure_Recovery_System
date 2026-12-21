import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from rescueai.db.models import OutboxEvent

EXECUTE_REQUESTED = "job.execute_requested"
ANALYSIS_REQUESTED = "job.analysis_requested"


class OutboxRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self,
        *,
        aggregate_type: str,
        aggregate_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
    ) -> OutboxEvent:
        event = OutboxEvent(
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
        )
        self._session.add(event)
        return event

    def add_execute_requested(self, job_id: uuid.UUID, expected_attempt: int) -> OutboxEvent:
        """``expected_attempt`` lets the worker recognise stale or duplicate messages: it only
        runs the job if this is exactly the attempt the message was published for."""
        return self.add(
            aggregate_type="job",
            aggregate_id=job_id,
            event_type=EXECUTE_REQUESTED,
            payload={"job_id": str(job_id), "expected_attempt": expected_attempt},
        )

    def add_analysis_requested(
        self, job_id: uuid.UUID, *, requested_by: str, request_id: uuid.UUID | None = None
    ) -> OutboxEvent:
        return self.add(
            aggregate_type="job",
            aggregate_id=job_id,
            event_type=ANALYSIS_REQUESTED,
            payload={
                "job_id": str(job_id),
                "request_id": str(request_id or uuid.uuid4()),
                "requested_by": requested_by,
            },
        )

    def claim_unpublished(self, *, limit: int) -> list[OutboxEvent]:
        """Oldest unpublished events, locked; rows held by another relay are skipped."""
        return list(
            self._session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.created_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )

    def recent_event_exists(
        self, aggregate_id: uuid.UUID, event_type: str, *, since: datetime
    ) -> bool:
        return (
            self._session.scalars(
                select(OutboxEvent.id)
                .where(
                    OutboxEvent.aggregate_id == aggregate_id,
                    OutboxEvent.event_type == event_type,
                    OutboxEvent.created_at >= since,
                )
                .limit(1)
            ).first()
            is not None
        )
